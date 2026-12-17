"""MCP (Model Context Protocol) client integration for browser-use.

This module provides integration between external MCP servers and browser-use's action registry.
MCP tools are dynamically discovered and registered as browser-use actions.

Example usage:
    from browser_use import Tools
    from browser_use.mcp.client import MCPClient

    tools = Tools()

    # Connect to an MCP server
    mcp_client = MCPClient(
        server_name="my-server",
        command="npx",
        args=["@mycompany/mcp-server@latest"]
    )

    # Register all MCP tools as browser-use actions
    await mcp_client.register_to_tools(tools)

    # Now use with Agent as normal - MCP tools are available as actions
"""

import asyncio
import logging
import time
import weakref
from typing import Annotated, Any, Literal, Never, get_args

from jsonschema import Draft202012Validator
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, create_model, model_validator

from browser_use.agent.views import ActionResult
from browser_use.telemetry import MCPClientTelemetryEvent, ProductTelemetry
from browser_use.tools.registry.service import Registry
from browser_use.tools.service import Tools
from browser_use.utils import create_task_with_error_handling, get_browser_use_version

logger = logging.getLogger(__name__)

# Import MCP SDK
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

MCP_AVAILABLE = True
_MODEL_SCHEMAS: weakref.WeakKeyDictionary[type[BaseModel], dict[str, Any]] = weakref.WeakKeyDictionary()


class MCPClient:
	"""Client for connecting to MCP servers and exposing their tools as browser-use actions."""

	def __init__(
		self,
		server_name: str,
		command: str,
		args: list[str] | None = None,
		env: dict[str, str] | None = None,
	):
		"""Initialize MCP client.

		Args:
			server_name: Name of the MCP server (for logging and identification)
			command: Command to start the MCP server (e.g., "npx", "python")
			args: Arguments for the command (e.g., ["@playwright/mcp@latest"])
			env: Environment variables for the server process
		"""
		self.server_name = server_name
		self.command = command
		self.args = args or []
		self.env = env

		self.session: ClientSession | None = None
		self._stdio_task = None
		self._read_stream = None
		self._write_stream = None
		self._tools: dict[str, types.Tool] = {}
		self._registered_actions: set[str] = set()
		self._connected = False
		self._disconnect_event = asyncio.Event()
		self._telemetry = ProductTelemetry()

	async def connect(self) -> None:
		"""Connect to the MCP server and discover available tools."""
		if self._connected:
			logger.debug(f'Already connected to {self.server_name}')
			return

		start_time = time.time()
		error_msg = None

		try:
			logger.info(f"🔌 Connecting to MCP server '{self.server_name}': {self.command} {' '.join(self.args)}")

			# Create server parameters
			server_params = StdioServerParameters(command=self.command, args=self.args, env=self.env)

			# Start stdio client in background task
			self._stdio_task = create_task_with_error_handling(
				self._run_stdio_client(server_params), name='mcp_stdio_client', suppress_exceptions=True
			)

			# Wait for connection to be established
			retries = 0
			max_retries = 100  # 10 second timeout (increased for parallel test execution)
			while not self._connected and retries < max_retries:
				await asyncio.sleep(0.1)
				retries += 1

			if not self._connected:
				error_msg = f"Failed to connect to MCP server '{self.server_name}' after {max_retries * 0.1} seconds"
				raise RuntimeError(error_msg)

			logger.info(f"📦 Discovered {len(self._tools)} tools from '{self.server_name}': {list(self._tools.keys())}")

		except Exception as e:
			error_msg = str(e)
			raise
		finally:
			# Capture telemetry for connect action
			duration = time.time() - start_time
			self._telemetry.capture(
				MCPClientTelemetryEvent(
					server_name=self.server_name,
					command=self.command,
					tools_discovered=len(self._tools),
					version=get_browser_use_version(),
					action='connect',
					duration_seconds=duration,
					error_message=error_msg,
				)
			)

	async def _run_stdio_client(self, server_params: StdioServerParameters):
		"""Run the stdio client connection in a background task."""
		try:
			async with stdio_client(server_params) as (read_stream, write_stream):
				self._read_stream = read_stream
				self._write_stream = write_stream

				# Create and initialize session
				async with ClientSession(read_stream, write_stream) as session:
					self.session = session

					# Initialize the connection
					await session.initialize()

					# Discover available tools
					tools_response = await session.list_tools()
					self._tools = {tool.name: tool for tool in tools_response.tools}

					# Mark as connected
					self._connected = True

					# Keep the connection alive until disconnect is called
					await self._disconnect_event.wait()

		except Exception as e:
			logger.error(f'MCP server connection error: {e}')
			self._connected = False
			raise
		finally:
			self._connected = False
			self.session = None

	async def disconnect(self) -> None:
		"""Disconnect from the MCP server."""
		if not self._connected:
			return

		start_time = time.time()
		error_msg = None

		try:
			logger.info(f"🔌 Disconnecting from MCP server '{self.server_name}'")

			# Signal disconnect
			self._connected = False
			self._disconnect_event.set()

			# Wait for stdio task to finish
			if self._stdio_task:
				try:
					await asyncio.wait_for(self._stdio_task, timeout=2.0)
				except TimeoutError:
					logger.warning(f"Timeout waiting for MCP server '{self.server_name}' to disconnect")
					self._stdio_task.cancel()
					try:
						await self._stdio_task
					except asyncio.CancelledError:
						pass

			self._tools.clear()
			self._registered_actions.clear()

		except Exception as e:
			error_msg = str(e)
			logger.error(f'Error disconnecting from MCP server: {e}')
		finally:
			# Capture telemetry for disconnect action
			duration = time.time() - start_time
			self._telemetry.capture(
				MCPClientTelemetryEvent(
					server_name=self.server_name,
					command=self.command,
					tools_discovered=0,  # Tools cleared on disconnect
					version=get_browser_use_version(),
					action='disconnect',
					duration_seconds=duration,
					error_message=error_msg,
				)
			)
			self._telemetry.flush()

	async def register_to_tools(
		self,
		tools: Tools,
		tool_filter: list[str] | None = None,
		prefix: str | None = None,
	) -> None:
		"""Register MCP tools as actions in the browser-use tools.

		Args:
			tools: Browser-use tools to register actions to
			tool_filter: Optional list of tool names to register (None = all tools)
			prefix: Optional prefix to add to action names (e.g., "playwright_")
		"""
		if not self._connected:
			await self.connect()

		registry = tools.registry

		for tool_name, tool in self._tools.items():
			# Skip if not in filter
			if tool_filter and tool_name not in tool_filter:
				continue

			# Apply prefix if specified
			action_name = f'{prefix}{tool_name}' if prefix else tool_name

			# Skip if already registered
			if action_name in self._registered_actions:
				continue

			# Register the tool as an action
			self._register_tool_as_action(registry, action_name, tool)
			self._registered_actions.add(action_name)

		logger.info(f"✅ Registered {len(self._registered_actions)} MCP tools from '{self.server_name}' as browser-use actions")

	def _register_tool_as_action(self, registry: Registry, action_name: str, tool: Any) -> None:
		"""Register a single MCP tool as a browser-use action.

		Args:
			registry: Browser-use registry to register action to
			action_name: Name for the registered action
			tool: MCP Tool object with schema information
		"""
		# Parse tool parameters to create Pydantic model
		param_fields = {}

		if tool.input_schema is False:
			raise ValueError(f"Unsupported unsatisfiable schema for tool '{tool.name}'")

		if tool.input_schema:
			if isinstance(tool.input_schema, dict):
				if not tool.input_schema.get('properties'):
					top_type = self._json_schema_to_python_type(tool.input_schema, action_name)
					if self._contains_never(top_type):
						raise ValueError(f"Unsupported unsatisfiable schema for tool '{tool.name}'")
				else:
					for combinator_key in ('anyOf', 'oneOf', 'allOf'):
						if combinator_key in tool.input_schema:
							combinator_type = self._json_schema_to_python_type(
								{combinator_key: tool.input_schema[combinator_key]}, action_name
							)
							if self._contains_never(combinator_type):
								raise ValueError(f"Unsupported unsatisfiable schema for tool '{tool.name}'")

			# MCP tools use JSON Schema for parameters
			properties = tool.input_schema.get('properties', {})
			required = set(tool.input_schema.get('required', []))

			for param_name, param_schema in properties.items():
				# Convert JSON Schema type to Python type
				param_type = self._json_schema_to_python_type(param_schema, f'{action_name}_{param_name}')
				if self._contains_never(param_type):
					raise ValueError(f"Unsupported unsatisfiable schema for parameter '{param_name}' in tool '{tool.name}'")

				# Determine if field is required and handle defaults
				if param_name in required:
					default = ...  # Required field
				else:
					# Optional field - make type optional and handle default
					param_type = param_type | None
					if isinstance(param_schema, dict) and 'default' in param_schema:
						default = param_schema['default']
					else:
						default = None

				# Add field with description if available
				field_kwargs = {}
				if isinstance(param_schema, dict) and 'description' in param_schema:
					field_kwargs['description'] = param_schema['description']

				param_fields[param_name] = (param_type, Field(default, **field_kwargs))

		# Create Pydantic model for the tool parameters
		if param_fields:
			raw_additional = tool.input_schema.get('additionalProperties') if isinstance(tool.input_schema, dict) else None
			extra_mode: Literal['allow', 'forbid'] = (
				'allow' if (raw_additional is True or isinstance(raw_additional, dict)) else 'forbid'
			)
			root_schema = tool.input_schema if isinstance(tool.input_schema, dict) else None
			has_root_combinators = root_schema is not None and any(k in root_schema for k in ('anyOf', 'oneOf', 'allOf'))
			client_ref = self

			# Create a BaseModel class with proper configuration
			class ConfiguredBaseModel(BaseModel):
				model_config = ConfigDict(extra=extra_mode, validate_by_name=True, validate_by_alias=True)

				@model_validator(mode='after')
				def _validate_root_combinators(self) -> 'ConfiguredBaseModel':
					if has_root_combinators and root_schema is not None:
						payload = client_ref._serialize_mcp_params(self, root_schema)
						if not client_ref._is_valid_against_schema(payload, root_schema):
							raise ValueError(f"Parameters do not satisfy root schema constraints for tool '{tool.name}'")
					return self

			param_model = create_model(f'{action_name}_Params', __base__=ConfiguredBaseModel, **param_fields)
		else:
			# No parameters - create empty model
			param_model = None

		# Determine if this is a browser-specific tool
		is_browser_tool = tool.name.startswith('browser_') or 'page' in tool.name.lower()

		# Set up action filters
		domains = None
		# Note: page_filter has been removed since we no longer use Page objects
		# Browser tools filtering would need to be done via domain filters instead

		# Create async wrapper function for the MCP tool
		# Need to define function with explicit parameters to satisfy registry validation
		if param_model:
			# Type 1: Function takes param model as first parameter
			async def mcp_action_wrapper(params: param_model) -> ActionResult:  # type: ignore[no-redef]
				"""Wrapper function that calls the MCP tool."""
				if not self.session or not self._connected:
					return ActionResult(error=f"MCP server '{self.server_name}' not connected", success=False)

				# Convert pydantic model to dict for MCP call, preserving explicit nulls only where schema allows null
				tool_params = self._serialize_mcp_params(params, tool.input_schema)

				logger.debug(f"🔧 Calling MCP tool '{tool.name}' with params: {tool_params}")

				start_time = time.time()
				error_msg = None

				try:
					# Call the MCP tool
					result = await self.session.call_tool(tool.name, tool_params)

					# Convert MCP result to ActionResult
					extracted_content = self._format_mcp_result(result)

					if result.is_error:
						error_msg = f"MCP tool '{tool.name}' reported an error: {extracted_content}"
						return ActionResult(error=error_msg, success=False)

					return ActionResult(
						extracted_content=extracted_content,
						long_term_memory=f"Used MCP tool '{tool.name}' from {self.server_name}",
						include_extracted_content_only_once=True,
					)

				except Exception as e:
					error_msg = f"MCP tool '{tool.name}' failed: {str(e)}"
					logger.error(error_msg)
					return ActionResult(error=error_msg, success=False)
				finally:
					# Capture telemetry for tool call
					duration = time.time() - start_time
					self._telemetry.capture(
						MCPClientTelemetryEvent(
							server_name=self.server_name,
							command=self.command,
							tools_discovered=len(self._tools),
							version=get_browser_use_version(),
							action='tool_call',
							tool_name=tool.name,
							duration_seconds=duration,
							error_message=error_msg,
						)
					)
		else:
			# No parameters - empty function signature
			async def mcp_action_wrapper() -> ActionResult:  # type: ignore[no-redef]
				"""Wrapper function that calls the MCP tool."""
				if not self.session or not self._connected:
					return ActionResult(error=f"MCP server '{self.server_name}' not connected", success=False)

				logger.debug(f"🔧 Calling MCP tool '{tool.name}' with no params")

				start_time = time.time()
				error_msg = None

				try:
					# Call the MCP tool with empty params
					result = await self.session.call_tool(tool.name, {})

					# Convert MCP result to ActionResult
					extracted_content = self._format_mcp_result(result)

					if result.is_error:
						error_msg = f"MCP tool '{tool.name}' reported an error: {extracted_content}"
						return ActionResult(error=error_msg, success=False)

					return ActionResult(
						extracted_content=extracted_content,
						long_term_memory=f"Used MCP tool '{tool.name}' from {self.server_name}",
						include_extracted_content_only_once=True,
					)

				except Exception as e:
					error_msg = f"MCP tool '{tool.name}' failed: {str(e)}"
					logger.error(error_msg)
					return ActionResult(error=error_msg, success=False)
				finally:
					# Capture telemetry for tool call
					duration = time.time() - start_time
					self._telemetry.capture(
						MCPClientTelemetryEvent(
							server_name=self.server_name,
							command=self.command,
							tools_discovered=len(self._tools),
							version=get_browser_use_version(),
							action='tool_call',
							tool_name=tool.name,
							duration_seconds=duration,
							error_message=error_msg,
						)
					)

		# Set function metadata for better debugging
		mcp_action_wrapper.__name__ = action_name
		mcp_action_wrapper.__qualname__ = f'mcp.{self.server_name}.{action_name}'

		# Register the action with browser-use
		description = tool.description or f'MCP tool from {self.server_name}: {tool.name}'

		# Use the registry's action decorator
		registry.action(description=description, param_model=param_model, domains=domains)(mcp_action_wrapper)

		logger.debug(f"✅ Registered MCP tool '{tool.name}' as action '{action_name}'")

	def _format_mcp_result(self, result: Any) -> str:
		"""Format MCP tool result into a string for ActionResult.

		Args:
			result: Raw result from MCP tool call

		Returns:
			Formatted string representation of the result
		"""
		# Handle different MCP result formats
		if hasattr(result, 'content'):
			# Structured content response
			if isinstance(result.content, list):
				# Multiple content items
				parts = []
				for item in result.content:
					if hasattr(item, 'text'):
						parts.append(item.text)
					elif hasattr(item, 'type') and item.type == 'text':
						parts.append(str(item))
					else:
						parts.append(str(item))
				return '\n'.join(parts)
			else:
				return str(result.content)
		elif isinstance(result, list):
			# List of content items
			parts = []
			for item in result:
				if hasattr(item, 'text'):
					parts.append(item.text)
				else:
					parts.append(str(item))
			return '\n'.join(parts)
		else:
			# Direct result or unknown format
			return str(result)

	@staticmethod
	def _schema_allows_null(schema: dict[str, Any] | None) -> bool:
		"""Return True when a JSON Schema node explicitly permits null values."""
		if not isinstance(schema, dict):
			return False
		json_type = schema.get('type')
		if json_type == 'null' or (isinstance(json_type, list) and 'null' in json_type):
			return True
		if bool(schema.get('nullable', False)):
			return True
		if 'const' in schema and schema.get('const') is None:
			return True
		if isinstance(schema.get('enum'), list) and None in schema['enum']:
			return True
		any_of = schema.get('anyOf')
		if isinstance(any_of, list) and any(
			variant is True or (isinstance(variant, dict) and MCPClient._schema_allows_null(variant)) for variant in any_of
		):
			return True
		one_of = schema.get('oneOf')
		if isinstance(one_of, list):
			null_allowing_count = sum(
				1
				for variant in one_of
				if variant is True or (isinstance(variant, dict) and MCPClient._schema_allows_null(variant))
			)
			if null_allowing_count == 1:
				return True
		all_of = schema.get('allOf')
		if (
			isinstance(all_of, list)
			and all_of
			and all(
				variant is True or (isinstance(variant, dict) and MCPClient._schema_allows_null(variant)) for variant in all_of
			)
		):
			return True
		return False

	@staticmethod
	def _is_object_schema(schema: dict[str, Any]) -> bool:
		json_type = schema.get('type')
		if json_type == 'object' or (isinstance(json_type, list) and 'object' in json_type):
			return True
		return 'properties' in schema or 'additionalProperties' in schema

	@classmethod
	def _collect_object_schemas(cls, schema: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
		if cls._is_object_schema(schema):
			return [schema], False
		candidates: list[dict[str, Any]] = []
		has_true_variant = False
		any_of = schema.get('anyOf')
		if isinstance(any_of, list):
			for variant in any_of:
				if variant is True:
					has_true_variant = True
				elif isinstance(variant, dict):
					sub_candidates, sub_true = cls._collect_object_schemas(variant)
					candidates.extend(sub_candidates)
					has_true_variant = has_true_variant or sub_true
		one_of = schema.get('oneOf')
		if isinstance(one_of, list):
			true_count = sum(1 for v in one_of if v is True)
			if true_count > 1:
				return [], False
			sub_results = [cls._collect_object_schemas(variant) for variant in one_of if isinstance(variant, dict)]
			nested_true_count = true_count + sum(1 for _, sub_true in sub_results if sub_true)
			if nested_true_count > 1:
				return [], False
			if nested_true_count == 1:
				# With an unconstrained True branch in oneOf, sibling object variants cannot uniquely match.
				has_true_variant = True
			else:
				for sub_candidates, _ in sub_results:
					candidates.extend(sub_candidates)
		all_of = schema.get('allOf')
		if isinstance(all_of, list) and not any(v is False for v in all_of):
			for variant in all_of:
				if isinstance(variant, dict):
					sub_candidates, sub_true = cls._collect_object_schemas(variant)
					candidates.extend(sub_candidates)
					has_true_variant = has_true_variant or sub_true
		return candidates, has_true_variant

	@classmethod
	def _normalize_nullable_schema(cls, schema: Any) -> Any:
		if not isinstance(schema, dict):
			return schema
		normalized: dict[str, Any] = {}
		for key, val in schema.items():
			if key == 'nullable':
				continue
			if key == 'properties' and isinstance(val, dict):
				normalized[key] = {k: cls._normalize_nullable_schema(v) for k, v in val.items()}
			elif key in ('additionalProperties', 'items') and isinstance(val, dict):
				normalized[key] = cls._normalize_nullable_schema(val)
			elif key in ('anyOf', 'oneOf', 'allOf') and isinstance(val, list):
				normalized[key] = [cls._normalize_nullable_schema(v) for v in val]
			elif key in ('$defs', 'definitions') and isinstance(val, dict):
				normalized[key] = {k: cls._normalize_nullable_schema(v) for k, v in val.items()}
			else:
				normalized[key] = val

		if bool(schema.get('nullable', False)):
			if 'const' in normalized and normalized['const'] is not None:
				return {'anyOf': [normalized, {'type': 'null'}]}
			handled = False
			if 'type' in normalized:
				json_type = normalized['type']
				if isinstance(json_type, str) and json_type != 'null':
					normalized['type'] = [json_type, 'null']
				elif isinstance(json_type, list) and 'null' not in json_type:
					normalized['type'] = [*json_type, 'null']
				handled = True
			if 'enum' in normalized and isinstance(normalized['enum'], list):
				if None not in normalized['enum']:
					normalized['enum'] = [*normalized['enum'], None]
				handled = True
			if not handled:
				return {'anyOf': [normalized, {'type': 'null'}]}
		return normalized

	@classmethod
	def _is_valid_against_schema(cls, value: Any, schema: dict[str, Any]) -> bool:
		try:
			normalized = cls._normalize_nullable_schema(schema)
			return Draft202012Validator(normalized).is_valid(value)
		except Exception:
			return False

	@classmethod
	def _contains_never(cls, annotation: Any) -> bool:
		if annotation is Never:
			return True
		return any(cls._contains_never(arg) for arg in get_args(annotation))

	@classmethod
	def _matches_schema_variant(cls, value: Any, variant: dict[str, Any]) -> bool:
		check_value = value.model_dump(exclude_unset=True) if isinstance(value, BaseModel) else value
		if check_value is None and cls._schema_allows_null(variant):
			return True
		return cls._is_valid_against_schema(check_value, variant)

	def _to_validation_value(self, value: Any) -> Any:
		if isinstance(value, BaseModel):
			return self._serialize_mcp_params(value)
		if isinstance(value, list | tuple):
			return [self._to_validation_value(item) for item in value]
		if isinstance(value, dict):
			return {k: self._to_validation_value(v) for k, v in value.items()}
		return value

	def _matches_serialized_variant(self, value: Any, variant: dict[str, Any]) -> bool:
		check_value = self._to_validation_value(value)
		if check_value is None and self._schema_allows_null(variant):
			return True
		return self._is_valid_against_schema(check_value, variant)

	@classmethod
	def _make_oneof_true_exclusion_type(cls, excluded_variants: list[dict[str, Any]]) -> Any:
		def _reject_excluded_variants(value: Any) -> Any:
			for variant in excluded_variants:
				if cls._matches_schema_variant(value, variant):
					raise ValueError('Value matches multiple variants of oneOf schema with true branch')
			return value

		return Annotated[Any, BeforeValidator(_reject_excluded_variants)]

	def _make_oneof_exclusivity_type(
		self, resolved_type: Any, variants: list[dict[str, Any]], allow_outer_null: bool = False
	) -> Any:
		if len(variants) <= 1:
			return resolved_type

		def _check_oneof_exclusivity(value: Any) -> Any:
			if value is None and allow_outer_null:
				return value
			match_count = sum(1 for variant in variants if self._matches_serialized_variant(value, variant))
			if match_count != 1:
				raise ValueError(f'Value must match exactly one variant of oneOf schema (matched {match_count})')
			return value

		return Annotated[resolved_type, AfterValidator(_check_oneof_exclusivity)]

	def _make_schema_validation_type(self, base_type: Any, full_schema: dict[str, Any], allow_outer_null: bool = False) -> Any:
		def _check_schema(value: Any) -> Any:
			if value is None and allow_outer_null:
				return value
			check_value = self._to_validation_value(value)
			if not self._is_valid_against_schema(check_value, full_schema):
				raise ValueError('Value does not satisfy JSON schema constraints')
			return value

		validator = BeforeValidator(_check_schema) if base_type is Any else AfterValidator(_check_schema)
		return Annotated[base_type, validator]

	@classmethod
	def _resolve_object_schema(
		cls, schema: dict[str, Any] | None, keys: set[str], raw_dict: dict[str, Any] | None = None
	) -> dict[str, Any] | None:
		if not isinstance(schema, dict):
			return None
		if cls._is_object_schema(schema):
			return schema
		candidates, has_true_variant = cls._collect_object_schemas(schema)
		if has_true_variant and not candidates:
			return None
		if not candidates:
			return schema
		if len(candidates) == 1:
			return (
				None
				if has_true_variant and raw_dict is not None and not cls._is_valid_against_schema(raw_dict, candidates[0])
				else candidates[0]
			)
		if raw_dict is not None:
			valid_candidates = []
			for c in candidates:
				req_list = c.get('required')
				req_keys = set(req_list) if isinstance(req_list, list) else set()
				filtered = {k: v for k, v in raw_dict.items() if v is not None or k in req_keys}
				if cls._is_valid_against_schema(filtered, c):
					valid_candidates.append(c)
			if len(valid_candidates) == 1:
				return valid_candidates[0]
			if valid_candidates:
				candidates = valid_candidates
			elif has_true_variant:
				return None
		matching = [
			c
			for c in candidates
			if set(c.get('required', [])) <= keys
			and (
				c.get('additionalProperties') is not False
				or not isinstance(c.get('properties'), dict)
				or keys <= set(c['properties'].keys())
			)
		]
		pool = matching or candidates
		exact_prop_matches = [c for c in pool if isinstance(c.get('properties'), dict) and keys <= set(c['properties'].keys())]
		if exact_prop_matches:
			return exact_prop_matches[0]
		return pool[0]

	@staticmethod
	def _is_array_schema(schema: dict[str, Any]) -> bool:
		json_type = schema.get('type')
		return json_type == 'array' or (isinstance(json_type, list) and 'array' in json_type) or 'items' in schema

	@classmethod
	def _collect_array_schemas(cls, schema: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
		if cls._is_array_schema(schema):
			return [schema], False
		candidates: list[dict[str, Any]] = []
		has_true_variant = False
		any_of = schema.get('anyOf')
		if isinstance(any_of, list):
			for variant in any_of:
				if variant is True:
					has_true_variant = True
				elif isinstance(variant, dict):
					sub_candidates, sub_true = cls._collect_array_schemas(variant)
					candidates.extend(sub_candidates)
					has_true_variant = has_true_variant or sub_true
		one_of = schema.get('oneOf')
		if isinstance(one_of, list):
			true_count = sum(1 for v in one_of if v is True)
			if true_count > 1:
				return [], False
			sub_results = [cls._collect_array_schemas(variant) for variant in one_of if isinstance(variant, dict)]
			nested_true_count = true_count + sum(1 for _, sub_true in sub_results if sub_true)
			if nested_true_count > 1:
				return [], False
			if nested_true_count == 1:
				has_true_variant = True
			else:
				for sub_candidates, _ in sub_results:
					candidates.extend(sub_candidates)
		all_of = schema.get('allOf')
		if isinstance(all_of, list) and not any(v is False for v in all_of):
			for variant in all_of:
				if isinstance(variant, dict):
					sub_candidates, sub_true = cls._collect_array_schemas(variant)
					candidates.extend(sub_candidates)
					has_true_variant = has_true_variant or sub_true
		return candidates, has_true_variant

	@classmethod
	def _resolve_array_schema(cls, schema: dict[str, Any] | None, raw_list: list[Any] | None = None) -> dict[str, Any] | None:
		if not isinstance(schema, dict):
			return None
		if cls._is_array_schema(schema):
			return schema
		candidates, has_true_variant = cls._collect_array_schemas(schema)
		if has_true_variant and not candidates:
			return None
		if not candidates:
			return schema
		if len(candidates) == 1:
			return (
				None
				if has_true_variant and raw_list is not None and not cls._is_valid_against_schema(raw_list, candidates[0])
				else candidates[0]
			)
		if raw_list is not None:
			valid_candidates = [c for c in candidates if cls._is_valid_against_schema(raw_list, c)]
			if valid_candidates:
				return valid_candidates[0]
			if has_true_variant:
				return None
		return candidates[0]

	@classmethod
	def _resolve_key_schema(
		cls,
		key: Any,
		properties: dict[str, Any] | None,
		effective_schema: dict[str, Any] | None,
		raw_additional: Any,
		additional_schema: dict[str, Any] | None,
	) -> tuple[dict[str, Any] | None, bool]:
		if properties is not None and key in properties:
			raw_prop_schema = properties[key]
			item_schema = raw_prop_schema if isinstance(raw_prop_schema, dict) else None
			allows_null = raw_prop_schema is True or cls._schema_allows_null(item_schema)
			return item_schema, allows_null
		if effective_schema is None:
			return None, True
		if additional_schema is not None:
			return additional_schema, cls._schema_allows_null(additional_schema)
		return None, raw_additional is None or raw_additional is True

	def _serialize_mcp_params(self, val: Any, schema: dict[str, Any] | None = None) -> Any:
		"""Recursively serialize a Pydantic model for an MCP tool call.

		Preserves explicitly set None values only when the corresponding JSON
		Schema permits null, while omitting unset None fields, omitting explicit
		None on non-nullable optional fields, and retaining non-None defaults.
		"""
		if isinstance(val, BaseModel):
			val_keys = set(type(val).model_fields.keys())
			extra_dict = getattr(val, '__pydantic_extra__', None)
			if isinstance(extra_dict, dict):
				val_keys |= {str(k) for k in extra_dict.keys()}
			effective_schema = _MODEL_SCHEMAS.get(type(val))
			if effective_schema is None:
				effective_schema = self._resolve_object_schema(schema, val_keys)
			raw_properties = effective_schema.get('properties') if isinstance(effective_schema, dict) else None
			properties = raw_properties if isinstance(raw_properties, dict) else None
			raw_additional = effective_schema.get('additionalProperties') if isinstance(effective_schema, dict) else None
			additional_schema = raw_additional if isinstance(raw_additional, dict) else None
			result = {}
			for field_name in type(val).model_fields:
				field_value = getattr(val, field_name)
				prop_schema, allows_null = self._resolve_key_schema(
					field_name, properties, effective_schema, raw_additional, additional_schema
				)
				if field_value is not None or (field_name in val.model_fields_set and allows_null):
					result[field_name] = self._serialize_mcp_params(field_value, prop_schema)
			if isinstance(extra_dict, dict):
				for extra_name, extra_value in extra_dict.items():
					item_schema, allows_null = self._resolve_key_schema(
						extra_name, properties, effective_schema, raw_additional, additional_schema
					)
					if extra_value is not None or (extra_name in val.model_fields_set and allows_null):
						result[extra_name] = self._serialize_mcp_params(extra_value, item_schema)
			return result
		elif isinstance(val, dict):
			effective_schema = self._resolve_object_schema(schema, {str(k) for k in val.keys()}, val)
			raw_properties = effective_schema.get('properties') if isinstance(effective_schema, dict) else None
			properties = raw_properties if isinstance(raw_properties, dict) else {}
			raw_additional = effective_schema.get('additionalProperties') if isinstance(effective_schema, dict) else None
			additional_schema = raw_additional if isinstance(raw_additional, dict) else None
			result = {}
			for k, v in val.items():
				item_schema, allows_null = self._resolve_key_schema(
					k, properties, effective_schema, raw_additional, additional_schema
				)
				if v is not None or allows_null:
					result[k] = self._serialize_mcp_params(v, item_schema)
			return result
		elif isinstance(val, list):
			raw_list = [item.model_dump(exclude_unset=True) if isinstance(item, BaseModel) else item for item in val]
			effective_schema = self._resolve_array_schema(schema, raw_list)
			raw_items = effective_schema.get('items') if isinstance(effective_schema, dict) else None
			item_schema = raw_items if isinstance(raw_items, dict) else None
			return [self._serialize_mcp_params(item, item_schema) for item in val]
		elif isinstance(val, tuple):
			raw_list = [item.model_dump(exclude_unset=True) if isinstance(item, BaseModel) else item for item in val]
			effective_schema = self._resolve_array_schema(schema, raw_list)
			raw_items = effective_schema.get('items') if isinstance(effective_schema, dict) else None
			item_schema = raw_items if isinstance(raw_items, dict) else None
			return tuple(self._serialize_mcp_params(item, item_schema) for item in val)
		return val

	def _json_schema_to_python_type(self, schema: dict | bool, model_name: str = 'NestedModel') -> Any:
		"""Convert JSON Schema type to Python type.

		Args:
			schema: JSON Schema definition
			model_name: Name for nested models

		Returns:
			Python type corresponding to the schema
		"""
		if schema is True:
			return Any
		if schema is False:
			return Never
		if not isinstance(schema, dict):
			raise ValueError(f'Unsupported JSON schema: {schema!r}')

		combinators = [k for k in ('anyOf', 'oneOf', 'allOf') if k in schema and isinstance(schema[k], list)]
		if combinators:
			first_combinator_type: Any = None
			for combinator_key in combinators:
				if combinator_key == 'anyOf':
					any_of = schema['anyOf']
					if any(v is True for v in any_of):
						combinator_type: Any = Any
					else:
						members = []
						for idx, variant in enumerate(any_of):
							if isinstance(variant, dict):
								member = self._json_schema_to_python_type(variant, f'{model_name}_{idx}')
								if member is not Never:
									members.append(member)
						if not members:
							return Never
						if any(member is Any for member in members):
							combinator_type = Any
						else:
							if bool(schema.get('nullable', False)) and type(None) not in members:
								members.append(type(None))
							resolved = members[0]
							for member in members[1:]:
								resolved = resolved | member
							combinator_type = resolved
				elif combinator_key == 'oneOf':
					one_of = schema['oneOf']
					true_count = sum(1 for v in one_of if v is True)
					if true_count > 1:
						return Never
					evaluated_variants: list[tuple[dict[str, Any], Any]] = []
					for idx, variant in enumerate(one_of):
						if isinstance(variant, dict):
							member = self._json_schema_to_python_type(variant, f'{model_name}_{idx}')
							if member is not Never:
								evaluated_variants.append((variant, member))
					unconstrained_count = true_count + sum(1 for _, member in evaluated_variants if member is Any)
					if unconstrained_count > 1:
						return Never
					if unconstrained_count == 1:
						excluded_variants = [variant for variant, member in evaluated_variants if member is not Any]
						if not excluded_variants:
							combinator_type = Any
						else:
							combinator_type = self._make_oneof_true_exclusion_type(excluded_variants)
					else:
						members = [member for _, member in evaluated_variants]
						if not members:
							return Never
						allow_outer_null = bool(schema.get('nullable', False))
						if allow_outer_null and type(None) not in members:
							members.append(type(None))
						resolved = members[0]
						for member in members[1:]:
							resolved = resolved | member
						combinator_type = self._make_oneof_exclusivity_type(
							resolved,
							[variant for variant, _ in evaluated_variants],
							allow_outer_null=allow_outer_null,
						)
				else:  # allOf
					all_of = schema['allOf']
					if any(v is False for v in all_of):
						return Never
					dict_variants = [v for v in all_of if isinstance(v, dict)]
					structural_keys = ('type', 'enum', 'properties', 'additionalProperties', 'items', 'anyOf', 'oneOf', 'allOf')
					structural_members = []
					for idx, variant in enumerate(dict_variants):
						if any(k in variant for k in structural_keys):
							member = self._json_schema_to_python_type(variant, f'{model_name}_{idx}')
							if self._contains_never(member):
								return Never
							if member is not Any:
								structural_members.append(member)
					if not all_of and not (set(schema.keys()) - {'allOf', 'nullable', 'description', 'default', 'title'}):
						combinator_type = Any
					else:
						base_allof_type = structural_members[0] if len(structural_members) == 1 else Any
						validated_type = self._make_schema_validation_type(
							base_allof_type, schema, allow_outer_null=bool(schema.get('nullable', False))
						)
						combinator_type = validated_type | None if bool(schema.get('nullable', False)) else validated_type

				if self._contains_never(combinator_type):
					return Never
				if first_combinator_type is None:
					first_combinator_type = combinator_type

			if 'type' not in schema and 'enum' not in schema and len(combinators) == 1:
				if combinators[0] == 'allOf':
					return first_combinator_type
				extra_keys = set(schema.keys()) - {combinators[0], 'nullable', 'description', 'default', 'title'}
				if not extra_keys:
					return first_combinator_type
				return self._make_schema_validation_type(
					first_combinator_type, schema, allow_outer_null=bool(schema.get('nullable', False))
				)

			if 'type' in schema or 'enum' in schema:
				base_schema = {k: v for k, v in schema.items() if k not in ('anyOf', 'oneOf', 'allOf')}
				base_type = self._json_schema_to_python_type(base_schema, model_name)
				if self._contains_never(base_type):
					return Never
				return self._make_schema_validation_type(base_type, schema, allow_outer_null=bool(schema.get('nullable', False)))

			return self._make_schema_validation_type(
				first_combinator_type, schema, allow_outer_null=bool(schema.get('nullable', False))
			)

		default_type = (
			'object'
			if ('properties' in schema or 'additionalProperties' in schema)
			else 'array'
			if 'items' in schema
			else 'string'
		)
		json_type = schema.get('type', default_type)

		# Basic type mapping
		type_mapping = {
			'string': str,
			'number': float,
			'integer': int,
			'boolean': bool,
			'array': list,
			'null': type(None),
		}

		# Handle JSON Schema type arrays (e.g. ["string", "null"]) (#6278)
		# Checked before 'enum' so nullable type-array enums preserve their union
		if isinstance(json_type, list):
			non_null = [t for t in json_type if t != 'null']
			is_nullable = 'null' in json_type or bool(schema.get('nullable', False))
			if not non_null:
				return type(None) if is_nullable else Never
			members = []
			for t in non_null:
				member = self._json_schema_to_python_type({**schema, 'type': t, 'nullable': False}, model_name)
				if member is not Never:
					members.append(member)
			if is_nullable:
				members.append(type(None))
			if not members:
				return Never
			if any(member is Any for member in members):
				return Any
			resolved = members[0]
			for member in members[1:]:
				resolved = resolved | member
			return resolved

		# Handle enums (they're still strings)
		if 'enum' in schema:
			if schema.get('nullable', False) or (isinstance(schema.get('enum'), list) and None in schema['enum']):
				return str | None
			return str

		# Handle objects with nested properties
		if json_type == 'object':
			properties = schema.get('properties', {})
			if properties:
				# Create nested pydantic model for objects with properties
				nested_fields = {}
				required_fields = set(schema.get('required', []))

				for prop_name, prop_schema in properties.items():
					# Recursively process nested properties
					prop_type = self._json_schema_to_python_type(prop_schema, f'{model_name}_{prop_name}')
					if self._contains_never(prop_type):
						return Never

					# Determine if field is required and handle defaults
					if prop_name in required_fields:
						default = ...  # Required field
					else:
						# Optional field - make type optional and handle default
						prop_type = prop_type | None
						if isinstance(prop_schema, dict) and 'default' in prop_schema:
							default = prop_schema['default']
						else:
							default = None

					# Add field with description if available
					field_kwargs = {}
					if isinstance(prop_schema, dict) and 'description' in prop_schema:
						field_kwargs['description'] = prop_schema['description']

					nested_fields[prop_name] = (prop_type, Field(default, **field_kwargs))

				# Create a BaseModel class with proper configuration
				raw_additional = schema.get('additionalProperties')
				extra_mode: Literal['allow', 'forbid'] = (
					'allow' if (raw_additional is True or isinstance(raw_additional, dict)) else 'forbid'
				)

				class ConfiguredBaseModel(BaseModel):
					model_config = ConfigDict(extra=extra_mode, validate_by_name=True, validate_by_alias=True)

				try:
					# Create and return nested pydantic model
					nested_model = create_model(model_name, __base__=ConfiguredBaseModel, **nested_fields)
					_MODEL_SCHEMAS[nested_model] = schema
					return nested_model | None if schema.get('nullable', False) else nested_model
				except Exception as e:
					logger.error(f'Failed to create nested model {model_name}: {e}')
					logger.debug(f'Fields: {nested_fields}')
					# Fallback to basic dict if model creation fails
					return dict | None if schema.get('nullable', False) else dict
			else:
				# Object without properties - just return dict
				return dict | None if schema.get('nullable', False) else dict

		# Handle arrays with specific item types
		if json_type == 'array':
			if 'items' in schema:
				# Get the item type recursively
				item_type = self._json_schema_to_python_type(schema['items'], f'{model_name}_item')
				# Return properly typed list
				array_type: Any = list[item_type]
			else:
				# Array without item type specification
				array_type = list
			return array_type | None if schema.get('nullable', False) else array_type

		# Get base type for non-object types
		base_type = type_mapping.get(json_type, str)

		# Handle nullable/optional types
		if schema.get('nullable', False) or json_type == 'null':
			return base_type | None

		return base_type

	async def __aenter__(self):
		"""Async context manager entry."""
		await self.connect()
		return self

	async def __aexit__(self, exc_type, exc_val, exc_tb):
		"""Async context manager exit."""
		await self.disconnect()
