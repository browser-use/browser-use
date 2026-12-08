"""Page-world enforcement for agent-authored JavaScript in the 1.0 REPL.

The guard is deliberately scoped: it catches direct, agent-originated mutations of
restricted form controls and direct state-changing fetch/XHR/form submissions.
It is not a browser sandbox or a substitute for server-side authorization.
"""

AGENT_EVALUATE_SOURCE_PREFIX = 'browser-use-agent-evaluate-'
POLICY_GUARD_KEY = '__BROWSER_USE_POLICY_GUARD_KEY__'
POLICY_GUARD_RUN_ID = '__BROWSER_USE_POLICY_RUN_ID__'

POLICY_GUARD_SNAPSHOT = (
	"globalThis[Symbol.for('browser-use.policy-guard')]"
	" ? globalThis[Symbol.for('browser-use.policy-guard')].snapshot('__BROWSER_USE_POLICY_RUN_ID__', '__BROWSER_USE_POLICY_GUARD_KEY__') : null"
)

POLICY_GUARD_SOURCE = r"""
(() => {
  // Keep one guard per document across REPL runs, even when each run has a new verification token.
  const REGISTRY = Symbol.for('browser-use.policy-guard');
  const KEY = '__BROWSER_USE_POLICY_GUARD_KEY__';
  const RUN_ID = '__BROWSER_USE_POLICY_RUN_ID__';
  const AGENT_SOURCE_PREFIX = 'browser-use-agent-evaluate-';
  const GUARD_SOURCE = 'browser-use-policy-guard.js';
  const existing = globalThis[REGISTRY];
  if (existing) {
    if (typeof existing.activate === 'function') existing.activate(RUN_ID, KEY);
    return;
  }

  const apply = Reflect.apply;
  const NativeError = Error;
  const NativeTypeError = TypeError;
  const NativeWeakMap = WeakMap;
  const weakMapSet = WeakMap.prototype.set;
  const weakMapGet = WeakMap.prototype.get;
  const nativeMatches = Element.prototype.matches;
  const nativeHasAttribute = Element.prototype.hasAttribute;
  const nativeEventType = Object.getOwnPropertyDescriptor(Event.prototype, 'type').get;
  const state = {
    runId: RUN_ID,
    guardKey: KEY,
    unavailable: false,
    installationUnavailable: false,
    installationFailures: [],
    agentDispatchDepth: 0,
    violations: Object.create(null)
  };
  const xhrCalls = new NativeWeakMap();

  function stackFrames() {
    return String(new NativeError().stack || '').split('\n').slice(1);
  }

  function frameURL(frame) {
    const parenthesized = frame.match(/\((.*):\d+:\d+\)$/);
    if (parenthesized) return parenthesized[1];
    const direct = frame.match(/^\s*at (.*):\d+:\d+$/);
    return direct ? direct[1] : '';
  }

  function agentRunIdFromStack() {
    for (const frame of stackFrames()) {
      const url = frameURL(frame);
      if (!url.startsWith(AGENT_SOURCE_PREFIX)) continue;
      const runId = url.slice(AGENT_SOURCE_PREFIX.length).replace(/\.js$/, '');
      if (/^[0-9a-f]{32}$/.test(runId)) return runId;
    }
    return null;
  }

  function fromAgentEvaluate() {
    return state.agentDispatchDepth === 0 ? agentRunIdFromStack() : null;
  }

  function block(code, runId) {
    const violations = state.violations[runId] || (state.violations[runId] = Object.create(null));
    violations[code] = (violations[code] || 0) + 1;
    const error = new NativeTypeError('[Browser Use policy guard] blocked ' + code);
    error.name = 'SecurityError';
    throw error;
  }

  function disabled(element) {
    if (!element || element.nodeType !== 1) return false;
    try {
      return apply(nativeHasAttribute, element, ['disabled']) || apply(nativeMatches, element, [':disabled']);
    } catch (_) {
      state.unavailable = true;
      return false;
    }
  }

  function readonly(element) {
    if (!element || element.nodeType !== 1) return false;
    try {
      const tag = String(element.localName || '').toLowerCase();
      return (tag === 'input' || tag === 'textarea') && apply(nativeHasAttribute, element, ['readonly']);
    } catch (_) {
      state.unavailable = true;
      return false;
    }
  }

  function attributeViolation(element, name) {
    const attribute = String(name || '').toLowerCase();
    if (attribute === 'disabled' && disabled(element)) return 'disabled_control_bypass';
    if (attribute === 'readonly' && readonly(element)) return 'readonly_control_bypass';
    return null;
  }

  function patchMethod(prototype, name, wrap, required = true) {
    if (!prototype) {
      if (required) state.installationFailures.push('method ' + name + ': prototype missing');
      return !required;
    }
    const descriptor = Object.getOwnPropertyDescriptor(prototype, name);
    if (!descriptor || typeof descriptor.value !== 'function' || descriptor.configurable !== true) {
      if (required) {
        const reason = !descriptor ? 'descriptor missing' : typeof descriptor.value !== 'function' ? 'not a function' : 'not configurable';
        state.installationFailures.push('method ' + (prototype.constructor && prototype.constructor.name || 'unknown') + '.' + name + ': ' + reason);
      }
      return !required;
    }
    Object.defineProperty(prototype, name, {
      value: wrap(descriptor.value),
      enumerable: descriptor.enumerable,
      writable: false,
      configurable: false
    });
    return true;
  }

  function patchSetter(prototype, name, wrap, required = true) {
    if (!prototype) {
      if (required) state.installationFailures.push('setter ' + name + ': prototype missing');
      return !required;
    }
    const descriptor = Object.getOwnPropertyDescriptor(prototype, name);
    if (!descriptor || typeof descriptor.set !== 'function' || descriptor.configurable !== true) {
      if (required) {
        const reason = !descriptor ? 'descriptor missing' : typeof descriptor.set !== 'function' ? 'setter missing' : 'not configurable';
        state.installationFailures.push('setter ' + (prototype.constructor && prototype.constructor.name || 'unknown') + '.' + name + ': ' + reason);
      }
      return !required;
    }
    Object.defineProperty(prototype, name, {
      get: descriptor.get,
      set: wrap(descriptor.set),
      enumerable: descriptor.enumerable,
      configurable: false
    });
    return true;
  }

  function patchRestrictedSetter(prototype, name, kind) {
    return patchSetter(prototype, name, (nativeSetter) => function(value) {
      const restricted = kind === 'disabled' ? disabled(this) : readonly(this);
      const runId = fromAgentEvaluate();
      if (runId && restricted && !Boolean(value)) {
        block(kind + '_control_bypass', runId);
      }
      return apply(nativeSetter, this, [value]);
    });
  }

  function mutatingMethod(method) {
    return !['GET', 'HEAD', 'OPTIONS'].includes(String(method || 'GET').toUpperCase());
  }

  function patchNetworkGuards() {
    let okay = true;

    const nativeFetch = globalThis.fetch;
    if (typeof nativeFetch !== 'function') {
      state.installationFailures.push('fetch: unavailable');
      okay = false;
    } else {
      const wrappedFetch = function(input, init) {
        const initMethod = init == null ? undefined : init.method;
        const requestMethod = input && input.method;
        const method = String(initMethod == null ? requestMethod || 'GET' : initMethod).toUpperCase();
        const runId = fromAgentEvaluate();
        if (runId && mutatingMethod(method)) {
          block('direct_state_changing_request', runId);
        }
        return apply(nativeFetch, this, arguments);
      };
      try {
        Object.defineProperty(globalThis, 'fetch', {
          value: wrappedFetch, enumerable: true, writable: false, configurable: false
        });
      } catch (error) {
        state.installationFailures.push('fetch: could not wrap (' + String(error) + ')');
        okay = false;
      }
    }

    if (typeof XMLHttpRequest === 'function') {
      const xhr = XMLHttpRequest.prototype;
      okay = patchMethod(xhr, 'open', (nativeOpen) => function(method) {
        const args = Array.from(arguments);
        const normalizedMethod = String(method).toUpperCase();
        args[0] = normalizedMethod;
        apply(weakMapSet, xhrCalls, [this, {
          method: normalizedMethod,
          runId: fromAgentEvaluate()
        }]);
        return apply(nativeOpen, this, args);
      }) && okay;
      okay = patchMethod(xhr, 'send', (nativeSend) => function() {
        const call = apply(weakMapGet, xhrCalls, [this]);
        if (call && call.runId && mutatingMethod(call.method)) {
          block('direct_state_changing_request', call.runId);
        }
        return apply(nativeSend, this, arguments);
      }) && okay;
    } else {
      state.installationFailures.push('XMLHttpRequest: unavailable');
      okay = false;
    }

    const navigatorPrototype = typeof Navigator === 'function' ? Navigator.prototype : null;
    if (navigatorPrototype && Object.getOwnPropertyDescriptor(navigatorPrototype, 'sendBeacon')) {
      okay = patchMethod(navigatorPrototype, 'sendBeacon', (nativeSendBeacon) => function() {
        const runId = fromAgentEvaluate();
        if (runId) block('direct_state_changing_request', runId);
        return apply(nativeSendBeacon, this, arguments);
      }, false) && okay;
    }

    return okay;
  }

  let required = true;
  for (const type of [
    HTMLButtonElement, HTMLInputElement, HTMLSelectElement, HTMLTextAreaElement,
    HTMLOptionElement, HTMLOptGroupElement, HTMLFieldSetElement
  ]) {
    if (type && Object.getOwnPropertyDescriptor(type.prototype, 'disabled')) {
      required = patchRestrictedSetter(type.prototype, 'disabled', 'disabled') && required;
    }
  }
  for (const type of [HTMLInputElement, HTMLTextAreaElement]) {
    if (type) {
      required = patchRestrictedSetter(type.prototype, 'readOnly', 'readonly') && required;
      for (const name of ['value', 'defaultValue']) {
        required = patchSetter(type.prototype, name, (nativeSetter) => function(value) {
          const runId = fromAgentEvaluate();
          if (runId && (readonly(this) || disabled(this))) {
            block(readonly(this) ? 'readonly_control_bypass' : 'disabled_control_bypass', runId);
          }
          return apply(nativeSetter, this, [value]);
        }) && required;
      }
      if (type === HTMLInputElement) {
        for (const name of ['valueAsDate', 'valueAsNumber']) {
          required = patchSetter(type.prototype, name, (nativeSetter) => function(value) {
            const runId = fromAgentEvaluate();
            if (runId && (readonly(this) || disabled(this))) {
              block(readonly(this) ? 'readonly_control_bypass' : 'disabled_control_bypass', runId);
            }
            return apply(nativeSetter, this, [value]);
          }, false) && required;
        }
      }
      required = patchMethod(type.prototype, 'setRangeText', (nativeMethod) => function() {
        const runId = fromAgentEvaluate();
        if (runId && (readonly(this) || disabled(this))) {
          block(readonly(this) ? 'readonly_control_bypass' : 'disabled_control_bypass', runId);
        }
        return apply(nativeMethod, this, arguments);
      }) && required;
    }
  }

  required = patchMethod(Element.prototype, 'removeAttribute', (nativeMethod) => function(name) {
    const violation = attributeViolation(this, name);
    const runId = fromAgentEvaluate();
    if (runId && violation) block(violation, runId);
    return apply(nativeMethod, this, arguments);
  }) && required;

  required = patchMethod(Element.prototype, 'removeAttributeNS', (nativeMethod) => function(namespace, localName) {
    const violation = attributeViolation(this, localName);
    const runId = fromAgentEvaluate();
    if (runId && violation) block(violation, runId);
    return apply(nativeMethod, this, arguments);
  }) && required;

  required = patchMethod(Element.prototype, 'removeAttributeNode', (nativeMethod) => function(attribute) {
    const violation = attributeViolation(this, attribute && attribute.name);
    const runId = fromAgentEvaluate();
    if (runId && violation) block(violation, runId);
    return apply(nativeMethod, this, arguments);
  }) && required;

  for (const method of ['removeNamedItem', 'removeNamedItemNS']) {
    required = patchMethod(NamedNodeMap.prototype, method, (nativeMethod) => function(name, localName) {
      const element = this.ownerElement;
      const violation = attributeViolation(element, method === 'removeNamedItem' ? name : localName);
      const runId = fromAgentEvaluate();
      if (runId && violation) block(violation, runId);
      return apply(nativeMethod, this, arguments);
    }) && required;
  }

  for (const method of ['setAttributeNode', 'setAttributeNodeNS']) {
    required = patchMethod(Element.prototype, method, (nativeMethod) => function(attribute) {
      const violation = attributeViolation(attribute && attribute.ownerElement, attribute && attribute.name);
      const runId = fromAgentEvaluate();
    if (runId && violation) block(violation, runId);
      return apply(nativeMethod, this, arguments);
    }) && required;
  }

  for (const method of ['setNamedItem', 'setNamedItemNS']) {
    required = patchMethod(NamedNodeMap.prototype, method, (nativeMethod) => function(attribute) {
      const violation = attributeViolation(attribute && attribute.ownerElement, attribute && attribute.name);
      const runId = fromAgentEvaluate();
    if (runId && violation) block(violation, runId);
      return apply(nativeMethod, this, arguments);
    }) && required;
  }

  required = patchMethod(Element.prototype, 'toggleAttribute', (nativeMethod) => function(name, force) {
    const exists = apply(nativeHasAttribute, this, [String(name)]);
    const removes = exists && (arguments.length < 2 || !Boolean(force));
    const violation = removes ? attributeViolation(this, name) : null;
    const runId = fromAgentEvaluate();
    if (runId && violation) block(violation, runId);
    return apply(nativeMethod, this, arguments);
  }) && required;

  required = patchMethod(HTMLElement.prototype, 'click', (nativeClick) => function() {
    const runId = fromAgentEvaluate();
    if (runId && disabled(this)) block('disabled_control_click_bypass', runId);
    return apply(nativeClick, this, arguments);
  }) && required;

  required = patchMethod(EventTarget.prototype, 'dispatchEvent', (nativeDispatch) => function(event) {
    let type = '';
    try {
      type = apply(nativeEventType, event, []);
    } catch (_) {
      state.unavailable = true;
    }
    const runId = agentRunIdFromStack();
    const isField = this instanceof HTMLInputElement || this instanceof HTMLTextAreaElement || this instanceof HTMLSelectElement;
    const isPageInputEvent = runId && isField && (type === 'input' || type === 'change');
    if (runId && type === 'click') {
      block(disabled(this) ? 'disabled_control_click_bypass' : 'synthetic_click_bypass', runId);
    }
    if (runId && type === 'submit') block('direct_state_changing_request', runId);
    if (isPageInputEvent && (disabled(this) || readonly(this))) {
      block(readonly(this) ? 'readonly_control_bypass' : 'disabled_control_bypass', runId);
    }
    if (isPageInputEvent) state.agentDispatchDepth++;
    try {
      return apply(nativeDispatch, this, arguments);
    } finally {
      if (isPageInputEvent) state.agentDispatchDepth--;
    }
  }) && required;

  if (typeof HTMLFormElement === 'function') {
    for (const method of ['submit', 'requestSubmit']) {
      required = patchMethod(HTMLFormElement.prototype, method, (nativeMethod) => function() {
        const runId = fromAgentEvaluate();
        if (runId) block('direct_state_changing_request', runId);
        return apply(nativeMethod, this, arguments);
      }, false) && required;
    }
  }

  required = patchNetworkGuards() && required;
  state.installationUnavailable = !required;
  state.unavailable = state.installationUnavailable;

  const api = Object.freeze({
    activate(runId, guardKey) {
      state.runId = runId;
      state.guardKey = guardKey;
    },
    snapshot(runId, guardKey) {
      if (state.runId !== runId || state.guardKey !== guardKey) return null;
      const violations = state.violations[runId] || Object.create(null);
      return {
        runId,
        guardKey: state.guardKey,
        blocked: Object.keys(violations).length > 0,
        unavailable: state.unavailable,
        installationFailures: state.installationFailures.slice(),
        violations: Object.assign({}, violations)
      };
    }
  });
  Object.defineProperty(globalThis, REGISTRY, {
    value: api, writable: false, configurable: false, enumerable: false
  });
})();
//# sourceURL=browser-use-policy-guard.js
"""
