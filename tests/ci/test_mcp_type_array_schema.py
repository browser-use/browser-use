"""Regression tests for JSON Schema type arrays in MCP tool registration (#6278)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp import types

from browser_use import Tools
from browser_use.mcp.client import MCPClient


def _make_client() -> MCPClient:
	client = MCPClient(server_name='test-server', command='test-command')
	client._telemetry = MagicMock()
	client._connected = True
	client.session = MagicMock()
	return client


def test_json_schema_type_array_nullable_string():
	"""An MCP parameter with type: ['string', 'null'] should resolve to str | None."""
	client = _make_client()
	param_type = client._json_schema_to_python_type({'type': ['string', 'null']})
	assert param_type == (str | None)


def test_json_schema_type_array_nullable_integer():
	"""An MCP parameter with type: ['integer', 'null'] should resolve to int | None."""
	client = _make_client()
	param_type = client._json_schema_to_python_type({'type': ['integer', 'null']})
	assert param_type == (int | None)


def test_json_schema_type_array_multi_type_union():
	"""An MCP parameter with type: ['string', 'integer'] should resolve to str | int."""
	client = _make_client()
	param_type = client._json_schema_to_python_type({'type': ['string', 'integer']})
	assert param_type == (str | int)


def test_json_schema_type_array_with_nullable_flag():
	"""A type array with nullable: True should append NoneType to the union (#6278)."""
	client = _make_client()
	param_type = client._json_schema_to_python_type({'type': ['string'], 'nullable': True})
	assert param_type == (str | None)

	multi_type = client._json_schema_to_python_type({'type': ['integer', 'string'], 'nullable': True})
	assert multi_type == (int | str | None)


def test_json_schema_type_array_with_enum():
	"""A nullable type array with an enum must retain nullability (#6278)."""
	client = _make_client()
	enum_type = client._json_schema_to_python_type({'type': ['string', 'null'], 'enum': ['asc', 'desc']})
	assert enum_type == (str | None)

	enum_flag = client._json_schema_to_python_type({'type': 'string', 'enum': ['asc', 'desc'], 'nullable': True})
	assert enum_flag == (str | None)


def test_register_action_with_type_array_parameter():
	"""Registering an action with a type array parameter must not crash with TypeError (#6278)."""
	client = _make_client()
	tools = Tools()
	tool = types.Tool(
		name='echo_nullable',
		description='Echo tool accepting nullable or union values',
		input_schema={
			'type': 'object',
			'properties': {
				'val_str': {'type': ['string', 'null']},
				'val_int': {'type': ['integer', 'null']},
				'val_union': {'type': ['string', 'number']},
				'val_enum': {'type': ['string', 'null'], 'enum': ['ready', 'pending']},
			},
			'required': ['val_str'],
		},
	)

	# Must succeed without raising TypeError: unhashable type: 'list'
	client._register_tool_as_action(tools.registry, 'echo_nullable', tool)
	assert 'echo_nullable' in tools.registry.registry.actions


@pytest.mark.asyncio
async def test_execute_action_preserves_explicit_null():
	"""Executing a registered action with an explicit null must pass {'value': None} to call_tool."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	tools = Tools()
	tool = types.Tool(
		name='nullable_echo',
		description='Echo tool accepting required nullable value',
		input_schema={
			'type': 'object',
			'properties': {
				'value': {'type': ['string', 'null']},
				'optional_param': {'type': ['string', 'null']},
			},
			'required': ['value'],
		},
	)

	client._register_tool_as_action(tools.registry, 'nullable_echo', tool)

	# Execute with explicit null for value, omitting optional_param
	result = await tools.registry.execute_action('nullable_echo', {'value': None})

	assert result.error is None
	# Ensure call_tool received {"value": None} and omitted absent optional_param
	client.session.call_tool.assert_awaited_once_with('nullable_echo', {'value': None})  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_execute_action_nested_nullable_direct():
	"""Executing a registered action with nested nullable schemas must preserve explicit nulls and omit unset fields."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	tools = Tools()
	tool = types.Tool(
		name='nested_echo',
		description='Echo tool with nested nullable and optional fields',
		input_schema={
			'type': 'object',
			'properties': {
				'value': {'type': ['string', 'null']},
				'omitted_top': {'type': 'string'},
				'nested': {
					'type': 'object',
					'properties': {
						'present': {'type': ['string', 'null']},
						'omitted': {'type': 'string'},
					},
					'required': ['present'],
				},
			},
			'required': ['value'],
		},
	)

	client._register_tool_as_action(tools.registry, 'nested_echo', tool)

	# Direct wrapper execution without sensitive_data
	result = await tools.registry.execute_action('nested_echo', {'value': None, 'nested': {'present': None}})

	assert result.error is None
	client.session.call_tool.assert_awaited_once_with(  # type: ignore[union-attr]
		'nested_echo',
		{'value': None, 'nested': {'present': None}},
	)


@pytest.mark.asyncio
async def test_execute_action_nested_nullable_with_sensitive_data():
	"""Revalidation under sensitive_data must preserve explicit nulls and not populate omitted fields as None."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	tools = Tools()
	tool = types.Tool(
		name='nested_echo_sensitive',
		description='Echo tool with nested nullable and optional fields under sensitive_data revalidation',
		input_schema={
			'type': 'object',
			'properties': {
				'value': {'type': ['string', 'null']},
				'omitted_top': {'type': 'string'},
				'nested': {
					'type': 'object',
					'properties': {
						'present': {'type': ['string', 'null']},
						'omitted': {'type': 'string'},
					},
					'required': ['present'],
				},
			},
			'required': ['value'],
		},
	)

	client._register_tool_as_action(tools.registry, 'nested_echo_sensitive', tool)

	# Sensitive data revalidation path
	result = await tools.registry.execute_action(
		'nested_echo_sensitive',
		{'value': None, 'nested': {'present': None}},
		sensitive_data={'irrelevant': 'value'},
	)

	assert result.error is None
	client.session.call_tool.assert_awaited_once_with(  # type: ignore[union-attr]
		'nested_echo_sensitive',
		{'value': None, 'nested': {'present': None}},
	)


@pytest.mark.asyncio
async def test_replace_sensitive_data_preserves_default_placeholder_redaction():
	"""Unset parameters with sensitive placeholders in their default must still be redacted."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	tools = Tools()
	tool = types.Tool(
		name='auth_echo',
		description='Echo tool with sensitive placeholder in default value',
		input_schema={
			'type': 'object',
			'properties': {
				'token': {'type': 'string', 'default': '<secret>auth_token</secret>'},
				'omitted': {'type': 'string'},
			},
		},
	)

	client._register_tool_as_action(tools.registry, 'auth_echo', tool)

	# Execute without providing token, but providing sensitive_data
	result = await tools.registry.execute_action(
		'auth_echo',
		{},
		sensitive_data={'auth_token': 'secret-xyz-123'},
	)

	assert result.error is None
	# The default placeholder must be replaced with the secret, and omitted must not be present
	client.session.call_tool.assert_awaited_once_with(  # type: ignore[union-attr]
		'auth_echo',
		{'token': 'secret-xyz-123'},
	)


@pytest.mark.asyncio
async def test_execute_action_omits_explicit_null_on_non_nullable_optional_string():
	"""Passing None for an optional non-nullable string must omit the field rather than sending null."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	tools = Tools()
	plain_tool = types.Tool(
		name='echo_label',
		description='Echo tool with plain optional string',
		input_schema={
			'type': 'object',
			'properties': {'label': {'type': 'string'}},
		},
	)
	nullable_tool = types.Tool(
		name='echo_nullable_label',
		description='Echo tool with nullable optional string',
		input_schema={
			'type': 'object',
			'properties': {'label': {'type': ['string', 'null']}},
		},
	)

	client._register_tool_as_action(tools.registry, 'echo_label', plain_tool)
	client._register_tool_as_action(tools.registry, 'echo_nullable_label', nullable_tool)

	# 1. Plain optional string passed explicit None via Tools.act must omit 'label'
	PlainAction = tools.registry.create_action_model(include_actions=['echo_label'])
	plain_action = PlainAction(echo_label={'label': None})  # type: ignore[call-arg]
	plain_result = await tools.act(plain_action, browser_session=None)  # type: ignore[arg-type]
	assert plain_result.error is None
	mock_call.assert_awaited_once_with('echo_label', {})

	# 2. Nullable optional string passed explicit None via Tools.act must send {'label': None}
	mock_call.reset_mock()
	NullableAction = tools.registry.create_action_model(include_actions=['echo_nullable_label'])
	nullable_action = NullableAction(echo_nullable_label={'label': None})  # type: ignore[call-arg]
	nullable_result = await tools.act(nullable_action, browser_session=None)  # type: ignore[arg-type]
	assert nullable_result.error is None
	mock_call.assert_awaited_once_with('echo_nullable_label', {'label': None})

	# 3. Nullable optional string omitted completely must omit 'label'
	mock_call.reset_mock()
	omitted_action = NullableAction(echo_nullable_label={})  # type: ignore[call-arg]
	omitted_result = await tools.act(omitted_action, browser_session=None)  # type: ignore[arg-type]
	assert omitted_result.error is None
	mock_call.assert_awaited_once_with('echo_nullable_label', {})


@pytest.mark.asyncio
async def test_execute_action_nested_and_array_nullable_vs_non_nullable():
	"""Nested objects and arrays preserve explicit nulls only on schema-nullable fields."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	tools = Tools()
	tool = types.Tool(
		name='complex_echo',
		description='Echo tool with nested and array objects mixing nullable and plain optional fields',
		input_schema={
			'type': 'object',
			'properties': {
				'nested': {
					'type': 'object',
					'properties': {
						'nullable_val': {'type': ['string', 'null']},
						'plain_opt': {'type': 'string'},
					},
				},
				'items': {
					'type': 'array',
					'items': {
						'type': 'object',
						'properties': {
							'nullable_val': {'type': ['string', 'null']},
							'plain_opt': {'type': 'string'},
						},
					},
				},
			},
		},
	)

	client._register_tool_as_action(tools.registry, 'complex_echo', tool)

	result = await tools.registry.execute_action(
		'complex_echo',
		{
			'nested': {'nullable_val': None, 'plain_opt': None},
			'items': [{'nullable_val': None, 'plain_opt': None}],
		},
	)

	assert result.error is None
	mock_call.assert_awaited_once_with(
		'complex_echo',
		{
			'nested': {'nullable_val': None},
			'items': [{'nullable_val': None}],
		},
	)


@pytest.mark.asyncio
async def test_execute_action_map_additional_properties_with_and_without_empty_properties():
	"""Map schemas preserve or omit explicit nulls per additionalProperties regardless of empty properties: {}."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	cases = [
		# (tool_name, labels_schema, payload_val, expected_labels)
		(
			'map_empty_props_nullable',
			{
				'type': 'object',
				'properties': {},
				'required': ['clear'],
				'additionalProperties': {'type': ['string', 'null']},
			},
			None,
			{'clear': None},
		),
		(
			'map_empty_props_nullable_str',
			{
				'type': 'object',
				'properties': {},
				'required': ['clear'],
				'additionalProperties': {'type': ['string', 'null']},
			},
			'tag',
			{'clear': 'tag'},
		),
		(
			'map_no_props_nullable',
			{
				'type': 'object',
				'required': ['clear'],
				'additionalProperties': {'type': ['string', 'null']},
			},
			None,
			{'clear': None},
		),
		(
			'map_no_props_nullable_str',
			{
				'type': 'object',
				'required': ['clear'],
				'additionalProperties': {'type': ['string', 'null']},
			},
			'tag',
			{'clear': 'tag'},
		),
		(
			'map_empty_props_non_nullable',
			{
				'type': 'object',
				'properties': {},
				'additionalProperties': {'type': 'string'},
			},
			None,
			{},
		),
		(
			'map_no_props_non_nullable',
			{
				'type': 'object',
				'additionalProperties': {'type': 'string'},
			},
			None,
			{},
		),
		(
			'map_no_props_non_nullable_str',
			{
				'type': 'object',
				'additionalProperties': {'type': 'string'},
			},
			'tag',
			{'clear': 'tag'},
		),
	]

	tools = Tools()
	for tool_name, labels_schema, payload_val, expected_labels in cases:
		mock_call.reset_mock()
		tool = types.Tool(
			name=tool_name,
			description='Echo tool accepting a map of labels',
			input_schema={
				'type': 'object',
				'properties': {'labels': labels_schema},
				'required': ['labels'],
			},
		)
		client._register_tool_as_action(tools.registry, tool_name, tool)
		Action = tools.registry.create_action_model(include_actions=[tool_name])
		action = Action(**{tool_name: {'labels': {'clear': payload_val}}})  # type: ignore[call-arg]
		result = await tools.act(action, browser_session=None)  # type: ignore[arg-type]
		assert result.error is None
		mock_call.assert_awaited_once_with(tool_name, {'labels': expected_labels})


def test_serialize_mcp_params_dict_properties_lookup_and_additional_properties_modes():
	"""Dict serialization checks properties first, then falls back to additionalProperties."""
	client = _make_client()

	# 1. Absent or True additionalProperties allows null
	assert client._serialize_mcp_params({'a': None}, {'type': 'object'}) == {'a': None}
	assert client._serialize_mcp_params({'a': None}, {'type': 'object', 'properties': {}}) == {'a': None}
	assert client._serialize_mcp_params({'a': None}, {'type': 'object', 'additionalProperties': True}) == {'a': None}

	# 2. False additionalProperties rejects null for unlisted keys
	assert client._serialize_mcp_params({'a': None}, {'type': 'object', 'additionalProperties': False}) == {}
	assert client._serialize_mcp_params({'a': None}, {'type': 'object', 'properties': {}, 'additionalProperties': False}) == {}

	# 3. Mixed properties + additionalProperties: lookup key in properties, fallback to additionalProperties
	mixed_schema_nullable_extra = {
		'type': 'object',
		'properties': {
			'known_nullable': {'type': ['string', 'null']},
			'known_plain': {'type': 'string'},
		},
		'additionalProperties': {'type': ['string', 'null']},
	}
	assert client._serialize_mcp_params(
		{'known_nullable': None, 'known_plain': None, 'extra': None},
		mixed_schema_nullable_extra,
	) == {'known_nullable': None, 'extra': None}

	mixed_schema_strict_extra = {
		'type': 'object',
		'properties': {
			'known_nullable': {'type': ['string', 'null']},
			'known_plain': {'type': 'string'},
		},
		'additionalProperties': {'type': 'string'},
	}
	assert client._serialize_mcp_params(
		{'known_nullable': None, 'known_plain': None, 'extra': None, 'extra_str': 'ok'},
		mixed_schema_strict_extra,
	) == {'known_nullable': None, 'extra_str': 'ok'}
