import os
import certifi
from dotenv import load_dotenv

load_dotenv()
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()

from typing import Any, TypedDict, Annotated
import operator
import uuid
import asyncio
import re
import psycopg
from psycopg.rows import dict_row
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command, interrupt
from langchain_core.messages import AnyMessage, HumanMessage, AIMessage, SystemMessage

from mcp_client import (
    llm,
    tavily_mcp_search,
    aviation_mcp_call,
    extract_destination,
    forecast_mcp_search,
    weather_mcp_search,
)


# ============================================================
# CONFIGURATION
# ============================================================

def get_database_url() -> str:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise ValueError("DATABASE_URL is missing. Configure your Render PostgreSQL URL.")
    if "sslmode=" not in database_url:
        separator = "&" if "?" in database_url else "?"
        database_url = f"{database_url}{separator}sslmode=require"
    return database_url


# ============================================================
# LANGGRAPH STATE
# ============================================================
class TravelState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], operator.add]
    user_query: str
    guardrail_allowed: bool
    guardrail_reason: str
    selected_agents: list[str]
    trip_constraints: dict[str, Any]
    supervisor_reasoning: str
    flight_results: str
    hotel_results: str
    weather_results: str
    budget_results: str
    itinerary: str
    approval_request: str
    approved: bool
    human_feedback: str
    final_response: str
    llm_calls: int


AGENT_ORDER = [
    "flight_agent",
    "hotel_agent",
    "weather_agent",
    "budget_agent",
    "itinerary_agent",
]


def _empty_constraints() -> dict[str, Any]:
    return {
        "destination": "",
        "origin": "",
        "duration": "",
        "budget": "",
        "travel_style": "",
        "special_preferences": [],
    }


def _safe_text(value: Any, fallback: str = "Not available") -> str:
    if value is None:
        return fallback
    value = str(value).strip()
    return value if value else fallback


def _run_async(coro):
    """Run MCP async functions safely from this synchronous LangGraph node."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    # FastAPI may already have an event loop. Run the coroutine in a worker thread.
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro).result()


def _is_travel_request(query: str) -> bool:
    """Be permissive: short destination-only requests are valid travel inputs."""
    return bool((query or "").strip())


# ============================================================
# SUPERVISOR (NO LLM CALL)
# ============================================================
def supervisor_agent(state: TravelState):
    query = _safe_text(state.get("user_query"), "")
    if not _is_travel_request(query):
        reason = (
            "TripMate AI can help with travel planning, destinations, flights, "
            "hotels, weather, transport, budgets and itineraries. Please enter a travel request."
        )
        return {
            "guardrail_allowed": False,
            "guardrail_reason": reason,
            "selected_agents": [],
            "trip_constraints": _empty_constraints(),
            "supervisor_reasoning": "Request did not match travel-related keywords.",
            "final_response": reason,
            "messages": [AIMessage(content=reason)],
        }

    # Run the complete workflow for every valid travel request.
    return {
        "guardrail_allowed": True,
        "guardrail_reason": "",
        "selected_agents": AGENT_ORDER.copy(),
        "trip_constraints": _empty_constraints(),
        "supervisor_reasoning": "All travel specialists selected to prepare a complete plan.",
        "messages": [AIMessage(content="Travel workflow selected.")],
    }


def guardrail_blocked_agent(state: TravelState):
    reason = _safe_text(state.get("final_response"), "This request is outside travel planning.")
    return {"final_response": reason, "messages": [AIMessage(content=reason)]}


# ============================================================
# FLIGHT AGENT (NO LLM CALL)
# ============================================================
def flight_agent(state: TravelState):
    try:
        airports = _run_async(aviation_mcp_call("list_airports"))
    except Exception as exc:
        airports = f"Airport lookup unavailable: {type(exc).__name__}: {exc}"

    try:
        airlines = _run_async(aviation_mcp_call("list_airlines"))
    except Exception as exc:
        airlines = f"Airline lookup unavailable: {type(exc).__name__}: {exc}"

    result = (
        "Airport reference data:\n" + str(airports)[:1800]
        + "\nAirline reference data:\n" + str(airlines)[:1200]
        + "\nNote: These reference lists do not confirm live schedules, fares, seats or bookings."
    )
    return {
        "flight_results": result,
        "messages": [AIMessage(content="Flight reference information collected.")],
    }


# ============================================================
# HOTEL AGENT (MCP SEARCH, NO LLM CALL)
# ============================================================
def hotel_agent(state: TravelState):
    query = f"Hotels and recommended areas to stay for this trip: {state.get('user_query', '')}"
    try:
        results = _run_async(tavily_mcp_search(query))
        hotel_results = str(results)[:3500]
    except Exception as exc:
        hotel_results = (
            "Live hotel search unavailable. Give general accommodation-area advice "
            "and clearly state that availability and prices must be checked. "
            f"Technical detail: {type(exc).__name__}: {exc}"
        )
    return {
        "hotel_results": hotel_results,
        "messages": [AIMessage(content="Hotel research collected.")],
    }


# ============================================================
# WEATHER AGENT (MCP SEARCH, NO LLM CALL)
# ============================================================
def weather_agent(state: TravelState):
    try:
        city = extract_destination(state.get("user_query", ""))
    except Exception:
        city = "the destination"

    try:
        current = _run_async(weather_mcp_search(city))
    except Exception as exc:
        current = f"Current weather unavailable: {type(exc).__name__}: {exc}"

    try:
        forecast = _run_async(forecast_mcp_search(city))
    except Exception as exc:
        forecast = f"Forecast unavailable: {type(exc).__name__}: {exc}"

    return {
        "weather_results": f"Destination identified: {city}\nCurrent weather:\n{current}\nForecast:\n{forecast}",
        "messages": [AIMessage(content="Weather research collected.")],
    }


# ============================================================
# BUDGET AGENT (NO LLM CALL)
# ============================================================
def budget_agent(state: TravelState):
    query = state.get("user_query", "")
    budget = "No budget specified by user."
    match = re.search(r"(?:₹|rs\.?|inr)\s?([\d,]+)", query, re.IGNORECASE)
    if match:
        budget = f"User-mentioned budget: INR {match.group(1)}."
    elif re.search(r"\b(budget|cheap|affordable|low.cost)\b", query, re.IGNORECASE):
        budget = "User prefers a budget-conscious trip; exact spending limit not supplied."

    budget_results = (
        f"{budget}\n"
        "Prepare an estimated breakdown for main transport, accommodation, food, "
        "local transport, entry fees and contingency. Do not present unverified "
        "prices as live quotes. State whether amounts are per person or group total."
    )
    return {
        "budget_results": budget_results,
        "messages": [AIMessage(content="Budget constraints collected.")],
    }


# ============================================================
# ITINERARY AGENT (THE ONLY LLM CALL ON INITIAL GENERATION)
# ============================================================
REQUIRED_SECTIONS = [
    "TRIP SUMMARY",
    "TRAVEL LOGISTICS",
    "ACCOMMODATION",
    "WEATHER",
    "DAY-BY-DAY ITINERARY",
    "ESTIMATED TRIP BUDGET",
    "IMPORTANT TRAVEL TIPS",
    "FINAL RECOMMENDATIONS",
]


def check_itinerary_completeness(itinerary: str) -> dict[str, Any]:
    upper = (itinerary or "").upper()
    missing = [heading for heading in REQUIRED_SECTIONS if heading not in upper]
    return {"is_complete": not missing, "missing_sections": missing}


def _build_itinerary_prompt(state: TravelState) -> str:
    return f"""
Create a COMPLETE but concise personal travel itinerary.

USER REQUEST:
{_safe_text(state.get('user_query'), 'Travel plan requested')}

FLIGHT RESEARCH:
{_safe_text(state.get('flight_results'))[:2200]}

HOTEL RESEARCH:
{_safe_text(state.get('hotel_results'))[:2200]}

WEATHER RESEARCH:
{_safe_text(state.get('weather_results'))[:1800]}

BUDGET INFORMATION:
{_safe_text(state.get('budget_results'))[:900]}

NON-NEGOTIABLE OUTPUT RULES:
- Make sensible assumptions when the user omits details. State assumptions briefly.
- Include every day in the requested duration. Do not omit days.
- Never invent confirmed flights, exact schedules, fares, hotel availability,
  reservations or live weather. Clearly label estimates and unavailable data.
- Completeness matters more than the number of attractions.
- If space is limited, include only 1-2 key attractions per day and shorten
  descriptions. Never remove a required section or requested day.
- Keep travel time realistic. Include meals, breaks and transfers.
- Currency should be INR for an India trip unless user specifies otherwise.
- Keep the whole response compact enough to fit the output limit.

OUTPUT IN MARKDOWN, IN THIS ORDER:

# YOUR PERSONAL TRAVEL ITINERARY

## 1. TRIP SUMMARY
Origin, destination, duration, dates/party size if given, travel style and assumptions.

## 2. TRAVEL LOGISTICS
Best transport, route, approximate journey time, airport/station transfers and local transport.

## 3. ACCOMMODATION
Best area to stay and concise hotel suggestions from research. If not verified,
label them as options to check, not confirmed availability.

## 4. WEATHER AND TRAVEL ADVICE
Use provided forecast if available; otherwise give seasonal guidance and say
that the forecast should be checked close to departure.

## 5. COMPLETE DAY-BY-DAY ITINERARY
For EVERY requested day include:
- Morning: time range, one key activity and location.
- Afternoon: time range, one key activity and location.
- Evening: time range, one key activity and location.
- Local food suggestion and transport note.
If duration is unclear, state the assumed duration and create a sensible short plan.

## 6. ESTIMATED TRIP BUDGET
Compact INR table/list: intercity transport, hotel, food, local transport,
activities and contingency; give a total range and say per-person or group basis.
If reliable prices are unavailable, explicitly label the numbers as rough estimates.

## 7. IMPORTANT TRAVEL TIPS
Booking, safety, local customs, clothing/packing and practical tips.

## 8. FINAL RECOMMENDATIONS
A short, complete conclusion with the most important booking and timing advice.

FINAL CHECK: all eight headings, all requested days, morning/afternoon/evening,
transport, stay, weather, budget and a proper ending must be present.
Return only the itinerary. Do not print this instruction.
"""


def itinerary_agent(state: TravelState):
    prompt = _build_itinerary_prompt(state)
    response = llm.invoke([
        SystemMessage(content=(
            "You are TripMate AI, an expert travel planner. Generate a complete "
            "and concise itinerary. Include every requested day and every required "
            "section. Use fewer attractions rather than omitting sections."
        )),
        HumanMessage(content=prompt),
    ])
    itinerary = response.text.strip()

    if not itinerary:
        itinerary = (
            "# YOUR PERSONAL TRAVEL ITINERARY\n\n"
            "TripMate could not generate the plan because the model returned an empty response. Please retry."
        )

    quality = check_itinerary_completeness(itinerary)
    if not quality["is_complete"]:
        # Do NOT automatically make a second LLM request: the current account
        # has a strict 1000 output-tokens-per-minute limit.
        missing = ", ".join(quality["missing_sections"])
        itinerary += (
            "\n\n---\n\n## COMPLETENESS NOTE\n"
            f"The model response did not include these expected headings: {missing}. "
            "Please request a shorter itinerary or increase MAX_OUTPUT_TOKENS."
        )

    return {
        "itinerary": itinerary,
        "approval_request": "Please review the complete draft itinerary. Approve it to finalize, or provide feedback for revision.",
        "messages": [AIMessage(content="Draft itinerary created for human review.")],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# ============================================================
# HUMAN APPROVAL INTERRUPT
# ============================================================
def human_approval_agent(state: TravelState):
    review = interrupt({
        "question": "Do you approve this itinerary?",
        "draft_itinerary": state.get("itinerary", ""),
        "approval_request": state.get("approval_request", ""),
        "selected_agents": state.get("selected_agents", []),
        "supervisor_reasoning": state.get("supervisor_reasoning", ""),
        "expected_response": {
            "approved": True,
            "feedback": "Optional revision feedback",
        },
    })
    return {
        "approved": bool(review.get("approved", False)),
        "human_feedback": str(review.get("feedback", "")).strip(),
        "messages": [AIMessage(content="Human review completed.")],
    }


# ============================================================
# FINAL AGENT
# Approved draft is reused. Revision uses ONE capped LLM call.
# ============================================================
def final_agent(state: TravelState):
    draft = _safe_text(state.get("itinerary"), "")

    if state.get("approved", False):
        final_response = draft
    else:
        feedback = _safe_text(
            state.get("human_feedback"),
            "Please improve the itinerary while preserving all required sections and days.",
        )
        revision_prompt = f"""
Revise this travel itinerary using the user's feedback.

USER REQUEST: {state.get('user_query', '')}
USER FEEDBACK: {feedback}
CURRENT DRAFT:
{draft}

Return the COMPLETE revised itinerary with these eight sections:
1. TRIP SUMMARY
2. TRAVEL LOGISTICS
3. ACCOMMODATION
4. WEATHER AND TRAVEL ADVICE
5. COMPLETE DAY-BY-DAY ITINERARY (include every requested day; morning, afternoon, evening)
6. ESTIMATED TRIP BUDGET
7. IMPORTANT TRAVEL TIPS
8. FINAL RECOMMENDATIONS

Preserve destination, origin, duration and dates unless feedback changes them.
Do not invent bookings, schedules, live fares or forecasts. Keep concise; reduce
attractions and descriptions rather than removing sections or days. Return only Markdown.
"""
        response = llm.invoke([
            SystemMessage(content="You revise travel itineraries while preserving completeness."),
            HumanMessage(content=revision_prompt),
        ])
        final_response = response.text.strip() or draft

    return {
        "final_response": final_response,
        "messages": [AIMessage(content=final_response)],
        "llm_calls": state.get("llm_calls", 0) + (0 if state.get("approved", False) else 1),
    }


# ============================================================
# ROUTING AND GRAPH
# ============================================================
ROUTE_MAP = {
    "guardrail_blocked": "guardrail_blocked",
    "flight_agent": "flight_agent",
    "hotel_agent": "hotel_agent",
    "weather_agent": "weather_agent",
    "budget_agent": "budget_agent",
    "itinerary_agent": "itinerary_agent",
}


def _selected_agents(state: TravelState) -> list[str]:
    selected = state.get("selected_agents", [])
    return [name for name in AGENT_ORDER if name in selected]


def route_from_supervisor(state: TravelState) -> str:
    if not state.get("guardrail_allowed", True):
        return "guardrail_blocked"
    selected = _selected_agents(state)
    return selected[0] if selected else "itinerary_agent"


def route_after_agent(current_agent: str):
    def route(state: TravelState) -> str:
        selected = _selected_agents(state)
        current_index = AGENT_ORDER.index(current_agent)
        for next_agent in AGENT_ORDER[current_index + 1:]:
            if next_agent in selected:
                return next_agent
        return "itinerary_agent"
    return route


graph = StateGraph(TravelState)
graph.add_node("supervisor", supervisor_agent)
graph.add_node("guardrail_blocked", guardrail_blocked_agent)
graph.add_node("flight_agent", flight_agent)
graph.add_node("hotel_agent", hotel_agent)
graph.add_node("weather_agent", weather_agent)
graph.add_node("budget_agent", budget_agent)
graph.add_node("itinerary_agent", itinerary_agent)
graph.add_node("human_approval", human_approval_agent)
graph.add_node("final_agent", final_agent)

graph.add_edge(START, "supervisor")
graph.add_conditional_edges("supervisor", route_from_supervisor, ROUTE_MAP)
graph.add_conditional_edges("flight_agent", route_after_agent("flight_agent"), ROUTE_MAP)
graph.add_conditional_edges("hotel_agent", route_after_agent("hotel_agent"), ROUTE_MAP)
graph.add_conditional_edges("weather_agent", route_after_agent("weather_agent"), ROUTE_MAP)
graph.add_conditional_edges("budget_agent", route_after_agent("budget_agent"), ROUTE_MAP)
graph.add_edge("itinerary_agent", "human_approval")
graph.add_edge("human_approval", "final_agent")
graph.add_edge("final_agent", END)
graph.add_edge("guardrail_blocked", END)


# ============================================================
# POSTGRES CHECKPOINTER
# ============================================================
DATABASE_URL = get_database_url()
_conn = psycopg.connect(DATABASE_URL, autocommit=True, row_factory=dict_row)
checkpointer = PostgresSaver(_conn)
checkpointer.setup()
travel_graph = graph.compile(checkpointer=checkpointer)


# ============================================================
# FASTAPI-FACING HELPERS
# ============================================================
def _interrupt_payload(result: dict[str, Any]) -> dict[str, Any] | None:
    interrupts = result.get("__interrupt__", [])
    if not interrupts:
        return None
    first = interrupts[0]
    payload = getattr(first, "value", first)
    return payload if isinstance(payload, dict) else {"value": payload}


def _serialize_result(result: dict[str, Any], thread_id: str) -> dict[str, Any]:
    messages = result.get("messages", [])
    last_message = messages[-1].content if messages else ""
    interrupt_payload = _interrupt_payload(result)
    answer = result.get("final_response") or last_message
    if interrupt_payload:
        answer = interrupt_payload.get("draft_itinerary") or result.get("itinerary", "")

    return {
        "thread_id": thread_id,
        "answer": answer,
        "requires_approval": interrupt_payload is not None,
        "approval_request": (
            interrupt_payload.get("approval_request", "")
            if interrupt_payload else result.get("approval_request", "")
        ),
        "flight_results": result.get("flight_results", ""),
        "hotel_results": result.get("hotel_results", ""),
        "weather_results": result.get("weather_results", ""),
        "budget_results": result.get("budget_results", ""),
        "itinerary": (
            interrupt_payload.get("draft_itinerary", "")
            if interrupt_payload else result.get("itinerary", "")
        ),
        "selected_agents": result.get("selected_agents", []),
        "trip_constraints": result.get("trip_constraints", {}),
        "supervisor_reasoning": result.get("supervisor_reasoning", ""),
        "guardrail_allowed": result.get("guardrail_allowed", True),
        "guardrail_reason": result.get("guardrail_reason", ""),
        "approved": result.get("approved"),
        "human_feedback": result.get("human_feedback", ""),
        "llm_calls": result.get("llm_calls", 0),
    }


def run_travel_agent(user_input: str, thread_id: str | None = None):
    """Start a new travel plan and pause at the human approval step."""
    if not thread_id:
        thread_id = f"user_{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id}}
    initial_state = {
        "messages": [HumanMessage(content=user_input)],
        "user_query": user_input,
        "guardrail_allowed": True,
        "guardrail_reason": "",
        "selected_agents": [],
        "trip_constraints": _empty_constraints(),
        "supervisor_reasoning": "",
        "flight_results": "",
        "hotel_results": "",
        "weather_results": "",
        "budget_results": "",
        "itinerary": "",
        "approval_request": "",
        "approved": False,
        "human_feedback": "",
        "final_response": "",
        "llm_calls": 0,
    }
    result = travel_graph.invoke(initial_state, config=config)
    return _serialize_result(result, thread_id)


def resume_travel_agent(thread_id: str, approved: bool, feedback: str = ""):
    """Resume a paused LangGraph thread after human review."""
    if not thread_id:
        raise ValueError("thread_id is required to resume a travel plan.")
    config = {"configurable": {"thread_id": thread_id}}
    result = travel_graph.invoke(
        Command(resume={"approved": approved, "feedback": feedback.strip()}),
        config=config,
    )
    return _serialize_result(result, thread_id)
