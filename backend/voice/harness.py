"""Session context, dialogue memory and bounded tool use for the driver assistant."""
import json
import logging
from dataclasses import dataclass

from .driver_tools import COMMAND_SCHEMAS, TOOLS_BY_NAME, command_from_tool
from .llm_service import AssistantUnavailable, parse_reply


logger = logging.getLogger(__name__)
MAX_OBSERVATIONS = 2
STATE_FIELDS = ("stage", "visible", "order", "focus", "pending", "draft", "price")


@dataclass(frozen=True)
class ObservationTool:
    """A read-only projection of the turn snapshot, with no executable callback."""

    name: str
    description: str
    fields: tuple[str, ...]

    def schema(self):
        return {
            "type": "function", "name": self.name, "description": self.description,
            "strict": True,
            "parameters": {"type": "object", "properties": {}, "required": [],
                           "additionalProperties": False},
        }


# General dialogue currently uses command tools only.
OBSERVATION_TOOLS: tuple[ObservationTool, ...] = ()


def shift_context(state):
    shift = state.get("replay", {})
    income = {}
    if "completed_fares" in state and not state.get("income_history_incomplete"):
        income["fragment_income_rub" if shift.get("shift_id") else "completed_trip_income_rub"] = sum(state["completed_fares"].values())
    if shift.get("shift_id"):
        income["shift_id"] = shift["shift_id"]
    return {**{key: state[key] for key in STATE_FIELDS}, "earnings": state.get("earnings"), "demand": state.get("demand"),
            **income, "trip_prompt": state.get("trip_prompt"),
            "district_drive": state.get("district_drive", False), "enroute_order": state.get("enroute_order")}


def dialogue_input(history, text):
    return [*history, {"role": "user", "content": text}]


def run_turn(request, messages, context, observations, command_schemas=COMMAND_SCHEMAS, *, orders=None):
    """Return an answer or hand a named driver action back to Django for execution.

    request is a generator so the voice path can forward speech events immediately.
    Once an observation was requested, the remainder of the turn is read-only.
    """
    readers = {tool.name: tool for tool in observations}
    read_schemas = [tool.schema() for tool in observations]
    allowed_commands = {schema["name"] for schema in command_schemas}
    inputs = list(messages)
    for step in range(MAX_OBSERVATIONS + 1):
        schemas = read_schemas if step < MAX_OBSERVATIONS else []
        if step == 0:
            schemas = [*command_schemas, *schemas]
        response = yield from request(inputs, schemas)
        if response.status != "completed":
            raise AssistantUnavailable("Incomplete model response")
        calls = [item for item in response.output if item.type == "function_call"]
        if not calls:
            logger.debug("Assistant reply step=%d", step + 1)
            return None, parse_reply(response.output_text, model=getattr(response, "model", None))
        if len(calls) != 1:
            raise AssistantUnavailable("Expected a single tool call")
        call = calls[0]
        if step == 0 and call.name in allowed_commands:
            args = (TOOLS_BY_NAME[call.name], json.loads(call.arguments))
            command = command_from_tool(*args) if orders is None else command_from_tool(*args, orders)
            logger.debug("Assistant proposed tool=%s", call.name)
            return command, None
        reader = readers.get(call.name)
        if reader is None or step >= MAX_OBSERVATIONS or json.loads(call.arguments) != {}:
            raise AssistantUnavailable("Observation not permitted")
        observation = {field: context[field] for field in reader.fields}
        logger.debug("Assistant observation tool=%s step=%d", reader.name, step + 1)
        inputs = [*inputs, *response.output, {
            "type": "function_call_output", "call_id": call.call_id,
            "output": json.dumps(observation, ensure_ascii=False),
        }]
