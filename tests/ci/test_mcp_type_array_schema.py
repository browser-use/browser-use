"""Regression tests for JSON Schema type arrays in MCP tool registration (#6278)."""

from typing import Any, Never
from unittest.mock import AsyncMock, MagicMock

import jsonschema
import pytest
from mcp import types
from pydantic import BaseModel, ValidationError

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
		sent_payload = mock_call.call_args.args[1]
		jsonschema.validate(instance=sent_payload, schema=tool.input_schema, cls=jsonschema.Draft202012Validator)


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


@pytest.mark.asyncio
async def test_execute_action_anyof_oneof_schemas_preserve_and_omit_nulls():
	"""anyOf/oneOf schemas resolve Python types and unwrap object/array schemas during serialization."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	tools = Tools()
	tool = types.Tool(
		name='anyof_echo',
		description='Echo tool using anyOf/oneOf schemas',
		input_schema={
			'type': 'object',
			'properties': {
				'nullable_str': {'anyOf': [{'type': 'string'}, {'type': 'null'}]},
				'strict_map': {
					'anyOf': [
						{'type': 'object', 'properties': {}, 'additionalProperties': {'type': 'string'}},
						{'type': 'null'},
					]
				},
				'nullable_map': {
					'anyOf': [
						{
							'type': 'object',
							'properties': {},
							'required': ['clear'],
							'additionalProperties': {'type': ['string', 'null']},
						},
						{'type': 'null'},
					]
				},
				'union_obj': {
					'oneOf': [
						{'type': 'object', 'properties': {'a': {'type': 'string'}}, 'required': ['a']},
						{'type': 'object', 'properties': {'b': {'type': ['string', 'null']}}, 'required': ['b']},
					]
				},
				'items': {
					'anyOf': [
						{
							'type': 'array',
							'items': {
								'type': 'object',
								'properties': {
									'keep': {'type': ['string', 'null']},
									'drop': {'type': 'string'},
								},
							},
						},
						{'type': 'null'},
					]
				},
			},
			'required': ['nullable_str', 'strict_map', 'nullable_map', 'union_obj', 'items'],
		},
	)
	client._register_tool_as_action(tools.registry, 'anyof_echo', tool)
	Action = tools.registry.create_action_model(include_actions=['anyof_echo'])
	action = Action(
		anyof_echo={  # type: ignore[call-arg]
			'nullable_str': None,
			'strict_map': {'clear': None, 'tag': 'ok'},
			'nullable_map': {'clear': None},
			'union_obj': {'b': None},
			'items': [{'keep': None, 'drop': None}],
		}
	)
	result = await tools.act(action, browser_session=None)  # type: ignore[arg-type]
	assert result.error is None
	expected = {
		'nullable_str': None,
		'strict_map': {'tag': 'ok'},
		'nullable_map': {'clear': None},
		'union_obj': {'b': None},
		'items': [{'keep': None}],
	}
	mock_call.assert_awaited_once_with('anyof_echo', expected)
	jsonschema.validate(instance=expected, schema=tool.input_schema, cls=jsonschema.Draft202012Validator)


@pytest.mark.asyncio
async def test_execute_action_mixed_properties_and_additional_properties_with_sensitive_data():
	"""Objects combining properties and additionalProperties allow extra keys and filter nulls."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	tools = Tools()
	tool = types.Tool(
		name='mixed_map_echo',
		description='Echo tool with mixed properties and additionalProperties',
		input_schema={
			'type': 'object',
			'properties': {
				'nullable_labels': {
					'type': 'object',
					'properties': {
						'known_nullable': {'type': ['string', 'null']},
						'known_plain': {'type': 'string'},
					},
					'required': ['clear'],
					'additionalProperties': {'type': ['string', 'null']},
				},
				'strict_labels': {
					'type': 'object',
					'properties': {
						'known_nullable': {'type': ['string', 'null']},
					},
					'additionalProperties': {'type': 'string'},
				},
			},
			'required': ['nullable_labels', 'strict_labels'],
		},
	)
	client._register_tool_as_action(tools.registry, 'mixed_map_echo', tool)
	Action = tools.registry.create_action_model(include_actions=['mixed_map_echo'])
	action = Action(
		mixed_map_echo={  # type: ignore[call-arg]
			'nullable_labels': {
				'known_nullable': None,
				'known_plain': None,
				'clear': None,
				'secret_key': '<secret>api_key</secret>',
			},
			'strict_labels': {
				'known_nullable': None,
				'extra_drop': None,
				'extra_keep': 'val',
			},
		}
	)
	result = await tools.act(action, browser_session=None, sensitive_data={'api_key': 'top-secret'})  # type: ignore[arg-type]
	assert result.error is None
	expected = {
		'nullable_labels': {
			'known_nullable': None,
			'clear': None,
			'secret_key': 'top-secret',
		},
		'strict_labels': {
			'known_nullable': None,
			'extra_keep': 'val',
		},
	}
	mock_call.assert_awaited_once_with('mixed_map_echo', expected)
	jsonschema.validate(instance=expected, schema=tool.input_schema, cls=jsonschema.Draft202012Validator)


def test_serialize_mcp_params_basemodel_boolean_property_and_additional_fallback():
	"""BaseModel serialization handles boolean property schemas and falls back to additionalProperties."""
	client = _make_client()

	class SampleModel(BaseModel):
		allowed_true: str | None = None
		extra_like: str | None = None

	m = SampleModel(allowed_true=None, extra_like=None)
	assert client._serialize_mcp_params(
		m,
		{
			'type': 'object',
			'properties': {'allowed_true': True},
			'additionalProperties': {'type': ['string', 'null']},
		},
	) == {'allowed_true': None, 'extra_like': None}
	assert (
		client._serialize_mcp_params(
			m,
			{
				'type': 'object',
				'properties': {'allowed_true': False},
				'additionalProperties': {'type': 'string'},
			},
		)
		== {}
	)


@pytest.mark.asyncio
async def test_execute_action_union_candidates_sharing_property_names_and_boolean_variants():
	"""Union object serialization uses the instantiated member schema and handles boolean variants."""
	from typing import Any

	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	assert client._json_schema_to_python_type({'anyOf': [True, {'type': 'string'}]}) is Any
	assert client._json_schema_to_python_type({'anyOf': [False, {'type': 'string'}]}) is str

	shared_union_schema = {
		'anyOf': [
			{
				'type': 'object',
				'properties': {'a': {'type': 'string'}, 'b': {'type': 'integer'}},
				'required': ['a'],
			},
			{
				'type': 'object',
				'properties': {'a': {'type': ['string', 'null']}},
				'required': ['a'],
			},
		]
	}

	# Raw dict fallback picks the variant matching a=None
	assert client._serialize_mcp_params({'a': None}, shared_union_schema) == {'a': None}
	assert client._serialize_mcp_params({'a': 'hi', 'b': None}, shared_union_schema) == {'a': 'hi'}

	tools = Tools()
	tool = types.Tool(
		name='shared_union_echo',
		description='Echo tool with union candidates sharing property names and boolean variant',
		input_schema={
			'type': 'object',
			'properties': {
				'payload': shared_union_schema,
				'freeform': {'anyOf': [True, {'type': 'string'}]},
			},
			'required': ['payload'],
		},
	)
	client._register_tool_as_action(tools.registry, 'shared_union_echo', tool)
	Action = tools.registry.create_action_model(include_actions=['shared_union_echo'])

	# Selects second variant where required 'a' allows null
	action_null = Action(shared_union_echo={'payload': {'a': None}, 'freeform': {'k': None}})  # type: ignore[call-arg]
	res_null = await tools.act(action_null, browser_session=None)  # type: ignore[arg-type]
	assert res_null.error is None
	expected_null = {'payload': {'a': None}, 'freeform': {'k': None}}
	mock_call.assert_awaited_once_with('shared_union_echo', expected_null)
	jsonschema.validate(instance=expected_null, schema=tool.input_schema, cls=jsonschema.Draft202012Validator)

	# Selects first variant where 'b' is non-nullable optional integer
	mock_call.reset_mock()
	action_first = Action(shared_union_echo={'payload': {'a': 'hi', 'b': None}})  # type: ignore[call-arg]
	res_first = await tools.act(action_first, browser_session=None)  # type: ignore[arg-type]
	assert res_first.error is None
	expected_first = {'payload': {'a': 'hi'}}
	mock_call.assert_awaited_once_with('shared_union_echo', expected_first)
	jsonschema.validate(instance=expected_first, schema=tool.input_schema, cls=jsonschema.Draft202012Validator)


def test_boolean_false_and_all_false_unions_return_never_and_reject_registration():
	"""Boolean False and unsatisfiable unions resolve to Never and are rejected during registration."""
	client = _make_client()

	assert client._json_schema_to_python_type(True) is Any
	assert client._json_schema_to_python_type(False) is Never
	assert client._json_schema_to_python_type({'anyOf': [False]}) is Never
	assert client._json_schema_to_python_type({'anyOf': [False, False]}) is Never
	assert client._json_schema_to_python_type({'anyOf': []}) is Never
	assert client._json_schema_to_python_type({'oneOf': [False]}) is Never
	assert client._json_schema_to_python_type({'oneOf': [False, False]}) is Never
	assert client._json_schema_to_python_type({'oneOf': []}) is Never
	assert client._json_schema_to_python_type({'oneOf': [True, True]}) is Never
	assert client._json_schema_to_python_type({'oneOf': [True, True, {'type': 'string'}]}) is Never
	assert client._json_schema_to_python_type({'oneOf': [True, False]}) is Any
	assert client._json_schema_to_python_type({'oneOf': [False, {'type': 'string'}]}) is str
	assert (
		client._json_schema_to_python_type(
			{'anyOf': [{'type': 'object', 'properties': {'x': False}, 'required': ['x']}, {'type': 'string'}]}
		)
		is str
	)

	invalid_schemas = [
		{'type': 'object', 'properties': {'x': False}, 'required': ['x']},
		{'type': 'object', 'properties': {'x': {'anyOf': [False, False]}}},
		{'type': 'object', 'properties': {'x': {'oneOf': [True, True]}}},
		{'type': 'object', 'properties': {'nested': {'type': 'object', 'properties': {'bad': False}, 'required': ['bad']}}},
		{'type': 'object', 'properties': {'arr': {'type': 'array', 'items': False}}},
	]
	for idx, bad_schema in enumerate(invalid_schemas):
		tools = Tools()
		tool = types.Tool(name=f'bad_tool_{idx}', description='Unsatisfiable tool', input_schema=bad_schema)
		with pytest.raises(ValueError, match='unsatisfiable'):
			client._register_tool_as_action(tools.registry, f'bad_tool_{idx}', tool)


@pytest.mark.asyncio
async def test_oneof_exclusivity_with_true_variant_and_nullability():
	"""oneOf enforces exclusivity when True variants are present across types, nullability, and serialization."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	assert client._schema_allows_null({'oneOf': [True, {'type': 'null'}]}) is False
	assert client._schema_allows_null({'oneOf': [True, True]}) is False
	assert client._schema_allows_null({'oneOf': [True, {'type': 'string'}]}) is True
	assert client._schema_allows_null({'oneOf': [False, {'type': 'null'}]}) is True
	assert client._schema_allows_null({'oneOf': [False, False]}) is False

	oneof_obj_schema = {'oneOf': [True, {'type': 'object', 'properties': {'a': {'type': 'string'}}}]}
	assert client._serialize_mcp_params({'a': None}, oneof_obj_schema) == {'a': None}

	anyof_multi_obj_with_true = {
		'anyOf': [
			True,
			{'type': 'object', 'properties': {'a': {'type': 'string'}}, 'required': ['a']},
			{'type': 'object', 'properties': {'b': {'type': 'string'}}, 'required': ['b']},
		]
	}
	assert client._serialize_mcp_params({'c': None}, anyof_multi_obj_with_true) == {'c': None}

	oneof_arr_schema = {'oneOf': [True, {'type': 'array', 'items': {'type': 'object', 'properties': {'a': {'type': 'string'}}}}]}
	assert client._serialize_mcp_params([{'a': None}], oneof_arr_schema) == [{'a': None}]

	tools = Tools()
	tool = types.Tool(
		name='oneof_echo',
		description='Echo tool testing oneOf exclusivity with True variants',
		input_schema={
			'type': 'object',
			'properties': {
				'val_not_str': {'oneOf': [True, {'type': 'string'}]},
				'val_not_null': {'oneOf': [True, {'type': 'null'}]},
				'opt_not_null': {'oneOf': [True, {'type': 'null'}]},
				'obj_or_true': oneof_obj_schema,
			},
			'required': ['val_not_str', 'val_not_null'],
		},
	)
	client._register_tool_as_action(tools.registry, 'oneof_echo', tool)
	Action = tools.registry.create_action_model(include_actions=['oneof_echo'])

	# oneOf: [True, {'type': 'string'}] must reject strings
	with pytest.raises(ValidationError):
		Action(oneof_echo={'val_not_str': 'hello', 'val_not_null': 'ok'})  # type: ignore[call-arg]

	# oneOf: [True, {'type': 'null'}] must reject null when required
	with pytest.raises(ValidationError):
		Action(oneof_echo={'val_not_str': 123, 'val_not_null': None})  # type: ignore[call-arg]

	# oneOf: [True, {'type': 'object', ...}] must reject objects matching the object variant
	with pytest.raises(ValidationError):
		Action(oneof_echo={'val_not_str': 123, 'val_not_null': 'ok', 'obj_or_true': {'a': 'hi'}})  # type: ignore[call-arg]

	# Valid non-string, non-null, and non-matching object values succeed and validate against Draft 2020-12
	action_valid = Action(
		oneof_echo={  # type: ignore[call-arg]
			'val_not_str': 123,
			'val_not_null': 'ok',
			'opt_not_null': None,
			'obj_or_true': {'a': None},
		}
	)
	res_valid = await tools.act(action_valid, browser_session=None)  # type: ignore[arg-type]
	assert res_valid.error is None
	expected_valid = {
		'val_not_str': 123,
		'val_not_null': 'ok',
		'obj_or_true': {'a': None},
	}
	mock_call.assert_awaited_once_with('oneof_echo', expected_valid)
	jsonschema.validate(instance=expected_valid, schema=tool.input_schema, cls=jsonschema.Draft202012Validator)

	# Nullable True branch of oneOf: [True, {'type': 'string'}] accepts None
	mock_call.reset_mock()
	action_none = Action(oneof_echo={'val_not_str': None, 'val_not_null': 42})  # type: ignore[call-arg]
	res_none = await tools.act(action_none, browser_session=None)  # type: ignore[arg-type]
	assert res_none.error is None
	expected_none = {'val_not_str': None, 'val_not_null': 42}
	mock_call.assert_awaited_once_with('oneof_echo', expected_none)
	jsonschema.validate(instance=expected_none, schema=tool.input_schema, cls=jsonschema.Draft202012Validator)


@pytest.mark.asyncio
async def test_oneof_non_true_exclusivity_array_resolution_allof_and_nullable_containers():
	"""Non-True oneOf exclusivity, nested/multi-array resolution, allOf, and nullable object/array schemas."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	# 1. Nested unconstrained anyOf([True, ...]) inside oneOf must not strip nulls via sibling array schema
	nested_true_arr_oneof = {
		'oneOf': [
			{'anyOf': [True, {'type': 'string'}]},
			{'type': 'array', 'items': {'type': 'object', 'properties': {'a': {'type': 'string'}}}},
		]
	}
	assert client._serialize_mcp_params([{'a': None}], nested_true_arr_oneof) == [{'a': None}]
	jsonschema.validate(instance=[{'a': None}], schema=nested_true_arr_oneof, cls=jsonschema.Draft202012Validator)

	# 2. Multiple array variants in oneOf pick the matching candidate instead of blindly picking index 0
	multi_arr_oneof = {
		'oneOf': [
			{'type': 'array', 'items': {'type': 'object', 'properties': {'a': {'type': 'string'}}, 'required': ['a']}},
			{'type': 'array', 'items': {'type': 'object', 'properties': {'a': {'type': ['string', 'null']}}, 'required': ['a']}},
		]
	}
	assert client._serialize_mcp_params([{'a': None}], multi_arr_oneof) == [{'a': None}]
	jsonschema.validate(instance=[{'a': None}], schema=multi_arr_oneof, cls=jsonschema.Draft202012Validator)

	# 3. anyOf with True and an array variant keeps non-matching array items intact
	anyof_true_arr = {'anyOf': [True, {'type': 'array', 'items': {'type': 'object', 'properties': {'a': {'type': 'string'}}}}]}
	assert client._serialize_mcp_params([{'a': None}], anyof_true_arr) == [{'a': None}]

	# 4. allOf with False and top-level combinator with properties reject registration
	assert client._json_schema_to_python_type({'allOf': [False, {'type': 'string'}]}) is Never
	for idx, bad_schema in enumerate(
		[
			{'type': 'object', 'properties': {'a': {'type': 'string'}}, 'allOf': [False]},
			{'type': 'object', 'properties': {'a': {'type': 'string'}}, 'oneOf': [True, True]},
		]
	):
		bad_tools = Tools()
		bad_tool = types.Tool(name=f'bad_top_{idx}', description='Bad top-level combinator', input_schema=bad_schema)
		with pytest.raises(ValueError, match='unsatisfiable'):
			client._register_tool_as_action(bad_tools.registry, f'bad_top_{idx}', bad_tool)

	# 5. nullable: True on object and array schemas produces nullable Python types
	assert client._json_schema_to_python_type({'type': 'object', 'nullable': True}) == (dict | None)
	assert client._json_schema_to_python_type({'type': 'array', 'items': {'type': 'string'}, 'nullable': True}) == (
		list[str] | None
	)
	nullable_obj_type = client._json_schema_to_python_type(
		{'type': 'object', 'properties': {'a': {'type': 'string'}}, 'nullable': True},
		'NullableObj',
	)
	assert type(None) in nullable_obj_type.__args__

	# 6. Full tool registration + Tools.act() for non-True oneOf exclusivity, array-of-model oneOf, and allOf
	tools = Tools()
	tool = types.Tool(
		name='advanced_schema_echo',
		description='Echo tool for oneOf exclusivity, array oneOf, and allOf',
		input_schema={
			'type': 'object',
			'properties': {
				'nested_oneof': {'oneOf': [{'oneOf': [True, {'type': 'string'}]}, {'type': 'integer'}]},
				'overlap_str': {'oneOf': [{'type': 'string'}, {'type': 'string', 'minLength': 3}]},
				'arr_oneof': {
					'oneOf': [
						{
							'type': 'array',
							'items': {
								'type': 'object',
								'properties': {'a': {'type': 'string'}},
								'required': ['a'],
								'additionalProperties': False,
							},
						},
						{
							'type': 'array',
							'items': {
								'type': 'object',
								'properties': {'b': {'type': 'integer'}},
								'required': ['b'],
								'additionalProperties': False,
							},
						},
					]
				},
				'allof_obj': {
					'allOf': [
						{'type': 'object', 'properties': {'a': {'type': ['string', 'null']}, 'b': {'type': 'string'}}},
						{'required': ['a']},
					]
				},
			},
			'required': ['nested_oneof', 'overlap_str', 'arr_oneof', 'allof_obj'],
		},
	)
	client._register_tool_as_action(tools.registry, 'advanced_schema_echo', tool)
	Action = tools.registry.create_action_model(include_actions=['advanced_schema_echo'])

	valid_base = {
		'nested_oneof': 12.5,
		'overlap_str': 'hi',
		'arr_oneof': [{'a': 'ok'}],
		'allof_obj': {'a': None, 'b': None},
	}

	# Rejects 123 (matches both inner oneOf[True, str] and integer)
	with pytest.raises(ValidationError):
		Action(advanced_schema_echo={**valid_base, 'nested_oneof': 123})  # type: ignore[call-arg]

	# Rejects 'abcd' (matches both string and minLength: 3)
	with pytest.raises(ValidationError):
		Action(advanced_schema_echo={**valid_base, 'overlap_str': 'abcd'})  # type: ignore[call-arg]

	# Rejects missing required 'a' enforced by second allOf variant
	with pytest.raises(ValidationError):
		Action(advanced_schema_echo={**valid_base, 'allof_obj': {}})  # type: ignore[call-arg]

	action_ok = Action(advanced_schema_echo=valid_base)  # type: ignore[call-arg]
	res = await tools.act(action_ok, browser_session=None)  # type: ignore[arg-type]
	assert res.error is None
	expected = {
		'nested_oneof': 12.5,
		'overlap_str': 'hi',
		'arr_oneof': [{'a': 'ok'}],
		'allof_obj': {'a': None},
	}
	mock_call.assert_awaited_once_with('advanced_schema_echo', expected)
	jsonschema.validate(instance=expected, schema=tool.input_schema, cls=jsonschema.Draft202012Validator)


@pytest.mark.asyncio
async def test_root_combinators_nested_nullable_and_allof_with_sibling_type():
	"""Multi-combinator root checks, root combinator validation, nested nullable: True, and allOf + type work end-to-end."""
	client = _make_client()
	mock_call = AsyncMock(return_value=types.CallToolResult(content=[types.TextContent(type='text', text='ok')]))
	client.session.call_tool = mock_call  # type: ignore[union-attr]

	# 1. Contradictory multi-combinator schemas (anyOf before allOf: [False]) resolve to Never and reject registration
	assert client._json_schema_to_python_type({'anyOf': [{'type': 'string'}], 'allOf': [False]}) is Never
	contradictory_root = types.Tool(
		name='contradictory_root',
		description='Contradictory root combinators',
		input_schema={
			'type': 'object',
			'properties': {'a': {'type': 'string'}},
			'anyOf': [{'required': ['a']}],
			'allOf': [False],
		},
	)
	with pytest.raises(ValueError, match='unsatisfiable'):
		client._register_tool_as_action(Tools().registry, 'contradictory_root', contradictory_root)

	# 2. Root allOf enforces required fields, nested nullable: True validates, and allOf + sibling type enforces constraints
	tools = Tools()
	tool = types.Tool(
		name='root_combo_echo',
		description='Echo tool testing root combinators, nested nullable: True, and allOf + type',
		input_schema={
			'type': 'object',
			'properties': {
				'a': {'type': 'string'},
				'nested_nullable_oneof': {
					'oneOf': [
						{'type': 'object', 'properties': {'x': {'type': 'string', 'nullable': True}}, 'required': ['x']},
						{'type': 'integer'},
					]
				},
				'true_vs_nullable_obj': {
					'oneOf': [
						True,
						{'type': 'object', 'properties': {'x': {'type': 'string', 'nullable': True}}, 'required': ['x']},
					]
				},
				'allof_single_min': {'allOf': [{'type': 'string', 'minLength': 3}]},
				'type_plus_allof': {'type': 'string', 'allOf': [{'minLength': 3}]},
			},
			'allOf': [{'required': ['a']}],
		},
	)
	client._register_tool_as_action(tools.registry, 'root_combo_echo', tool)
	Action = tools.registry.create_action_model(include_actions=['root_combo_echo'])

	# Root allOf rejects missing/non-nullable-null 'a'
	with pytest.raises(ValidationError):
		Action(root_combo_echo={})  # type: ignore[call-arg]
	with pytest.raises(ValidationError):
		Action(root_combo_echo={'a': None})  # type: ignore[call-arg]

	# Nested nullable: True inside oneOf[True, obj] rejects {'x': None} because it matches both True and obj
	with pytest.raises(ValidationError):
		Action(root_combo_echo={'a': 'ok', 'true_vs_nullable_obj': {'x': None}})  # type: ignore[call-arg]

	# Single-variant allOf and type+allOf enforce minLength: 3
	with pytest.raises(ValidationError):
		Action(root_combo_echo={'a': 'ok', 'allof_single_min': 'ab'})  # type: ignore[call-arg]
	with pytest.raises(ValidationError):
		Action(root_combo_echo={'a': 'ok', 'type_plus_allof': 'ab'})  # type: ignore[call-arg]

	# Nested nullable: True inside non-True oneOf accepts {'x': None}
	action_ok = Action(
		root_combo_echo={  # type: ignore[call-arg]
			'a': 'ok',
			'nested_nullable_oneof': {'x': None},
			'true_vs_nullable_obj': {'x': 123},
			'allof_single_min': 'abc',
			'type_plus_allof': 'xyz',
		}
	)
	res = await tools.act(action_ok, browser_session=None)  # type: ignore[arg-type]
	assert res.error is None
	expected = {
		'a': 'ok',
		'nested_nullable_oneof': {'x': None},
		'true_vs_nullable_obj': {'x': 123},
		'allof_single_min': 'abc',
		'type_plus_allof': 'xyz',
	}
	mock_call.assert_awaited_once_with('root_combo_echo', expected)
	normalized_schema = client._normalize_nullable_schema(tool.input_schema)
	jsonschema.validate(instance=expected, schema=normalized_schema, cls=jsonschema.Draft202012Validator)
