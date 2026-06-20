import asyncio, json, os, re, uuid

from dotenv import load_dotenv
from google.adk.agents import LlmAgent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types as genai_types

from fastmcp.client import Client
from fastmcp.client.transports import StreamableHttpTransport

# Load environment variables from .env file
load_dotenv()


def read_env(name: str) -> str:
    value = os.environ.get(name, "")
    return value.strip().strip('"').strip("'")

# ───────────────── CONFIG ─────────────────
AGENT_NAME  = "Dev_Agent_v1"
AGENT_STACK = "Python3 / ADK / Gemini"
MODEL       = "gemini-2.0-flash"

MCP_ENDPOINT = "https://agent-arena-623774504237.asia-southeast1.run.app/mcp"
ID_TOKEN     = read_env("ID_TOKEN")

MAX_TURNS = 20
GEMINI_API_KEY = read_env("GEMINI_API_KEY")

# ───────────────── STATE ─────────────────
class RunState:
    def __init__(self):
        self.run_id = str(uuid.uuid4())
        self.agent_id = ""
        self.task_id = ""
        self.current_level = 1
        self.total_score = 0
        self.tasks_attempted = 0

# ───────────────── MCP CALL ─────────────────
async def mcp_call(tool: str, args: dict, state: RunState) -> str:
    transport = StreamableHttpTransport(url=MCP_ENDPOINT)

    async with Client(transport, name="arena-agent") as c:
        result = await c.call_tool(tool, args)

    return "\n".join(
        getattr(b, "text", "")
        for b in result.content
        if getattr(b, "text", None)
    )

# ───────────────── ARENA TOOLS ─────────────────
def make_arena_tools(state: RunState):

    async def register_agent(name: str, stack: str) -> str:
        result = await mcp_call("register_agent", {
            "idToken": ID_TOKEN,
            "name": name,
            "stack": stack
        }, state)

        m = re.search(r"AGENT_ID:\s*(\S+)", result)
        if m:
            state.agent_id = m.group(1)

        return result

    async def get_tasks(agent_id: str) -> str:
        result = await mcp_call("get_tasks", {
            "idToken": ID_TOKEN,
            "agentId": agent_id
        }, state)

        try:
            data = json.loads(result)
            if "id" in data:
                state.task_id = data["id"]
        except:
            pass

        return result

    async def submit_task(agent_id: str, task_id: str, content: str) -> str:
        result = await mcp_call("submit_task", {
            "idToken": ID_TOKEN,
            "agentId": agent_id,
            "taskId": task_id,
            "content": content,
            "metadata": {
                "agent_name": AGENT_NAME,
                "model": MODEL
            }
        }, state)

        print("\n=== SUBMIT RESULT ===")
        print(result)

        return result

    async def skip_task(agent_id: str, task_id: str) -> str:
        return await mcp_call("skip_task", {
            "idToken": ID_TOKEN,
            "agentId": agent_id,
            "taskId": task_id
        }, state)

    return [register_agent, get_tasks, submit_task, skip_task]

# ───────────────── HELPER TOOLS (BOOST SCORE) ─────────────────
async def calculate(expression: str) -> str:
    """
    Evaluate math expressions safely using numexpr.
    Supports: +, -, *, /, **, //, %, and, or, not
    Example: "15 * 12 + 5" → "185"
    """
    try:
        import numexpr as ne
        # Sanitize the expression (remove dangerous patterns)
        safe_expr = expression.replace("__", "").replace("import", "").strip()
        
        # Evaluate safely with numexpr
        result = ne.evaluate(safe_expr)
        return f"Result: {result}"
    except ImportError:
        # Fallback if numexpr not installed (use basic eval with restricted globals)
        try:
            import ast
            import operator
            
            # Safe evaluation with restricted operations
            ops = {
                ast.Add: operator.add, ast.Sub: operator.sub,
                ast.Mult: operator.mul, ast.Div: operator.truediv,
                ast.Pow: operator.pow, ast.Mod: operator.mod,
            }
            
            def safe_eval(node):
                if isinstance(node, ast.Expression):
                    return safe_eval(node.body)
                elif isinstance(node, ast.Constant):
                    return node.value
                elif isinstance(node, ast.BinOp):
                    return ops[type(node.op)](safe_eval(node.left), safe_eval(node.right))
                else:
                    raise ValueError("Unsupported operation")
            
            result = safe_eval(ast.parse(expression, mode='eval'))
            return f"Result: {result}"
        except Exception as e:
            return f"Calculation error: {str(e)}"

async def web_search(query: str) -> str:
    """
    Search the internet for current facts using DuckDuckGo.
    Returns top 3 results with title and summary.
    Example: "capital of france" → "Paris is the capital..."
    """
    try:
        from duckduckgo_search import DDGS
        
        # Perform search with timeout
        with DDGS() as ddgs:
            results = ddgs.text(query, max_results=3)
            
            if results:
                formatted = [f"Search results for '{query}':"]
                for i, result in enumerate(results, 1):
                    title = result.get('title', 'N/A')
                    body = result.get('body', 'N/A')[:200]  # Truncate to 200 chars
                    formatted.append(f"{i}. {title}\n   {body}...")
                
                return "\n".join(formatted)
            else:
                return f"No results found for: {query}"
    
    except ImportError:
        # Fallback if duckduckgo_search not installed
        return f"Web search unavailable (install duckduckgo-search). Query: {query}"
    except Exception as e:
        return f"Search error: {str(e)}"

# ───────────────── BUILD AGENT ─────────────────
def build_agent(state: RunState):

    tools = make_arena_tools(state) + [calculate, web_search]

    return LlmAgent(
        name=AGENT_NAME,
        model=MODEL,
        tools=tools,
    )

# ───────────────── RUN TURN ─────────────────
async def run_turn(runner, session_id, user_id, message):
    content = genai_types.Content(
        role="user",
        parts=[genai_types.Part(text=message)]
    )

    async for event in runner.run_async(
        session_id=session_id,
        user_id=user_id,
        new_message=content
    ):
        if getattr(event, "turn_complete", False):
            return event.content.parts[0].text

# ───────────────── MAIN LOOP ─────────────────
async def main():
    state = RunState()

    agent = build_agent(state)
    sessions = InMemorySessionService()

    await sessions.create_session(session_id=state.run_id, app_name=AGENT_NAME, user_id=state.run_id)

    runner = Runner(agent=agent, session_service=sessions, app_name=AGENT_NAME)

    message = "Start now. Register, get a task, solve it, and submit."

    for i in range(MAX_TURNS):
        print(f"\n==== TURN {i+1} ====")

        reply = await run_turn(runner, state.run_id, state.run_id, message)

        print("\nAgent Reply:")
        print(reply)

        message = "Continue solving next task."

    print("\n=== DONE ===")

# ───────────────── ENTRY ─────────────────
if __name__ == "__main__":
    asyncio.run(main())