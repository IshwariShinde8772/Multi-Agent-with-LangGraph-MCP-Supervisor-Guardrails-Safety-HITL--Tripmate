# Multi-Agent-with-LangGraph-MCP-Supervisor-Guardrails-Safety-HITL--Tripmate

## Gemini setup

TripMate uses Gemini 3.8 Flash for destination extraction, itinerary generation,
and requested itinerary revisions. Install the project dependencies:

```powershell
pip install -r requirements.txt
```

Add these values to `.env` (or configure them in your deployment environment):

```dotenv
GOOGLE_API_KEY=your_google_ai_studio_api_key
GEMINI_MODEL=gemini-3.8-flash
MAX_OUTPUT_TOKENS=12000
DATABASE_URL=your_postgresql_connection_string
```

`MAX_OUTPUT_TOKENS` is the maximum response size configured per model call; it
does not guarantee API quota. Gemini API rate limits depend on the Google Cloud
project and its usage tier. Gemini's thinking level is configured as `low`.
The other MCP integrations may also need their respective API keys
(`TAVILY_API_KEY`, `AVIATION_STACK_API_KEY`, and `OPENWEATHER_API_KEY`) for live
research.

The human approval step reuses the existing draft when approved. A revision
request with feedback makes a new Gemini call.