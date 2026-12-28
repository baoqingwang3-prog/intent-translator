"""Read-only stdio host. All operator paths and the manifest seal come from the launcher."""
import json
import sys
from pathlib import Path

from .research import Laboratory, Gap, encode, atomic, seal


def reply(event, used):
    """Expose only citation ids the independent replay engine will accept."""
    data, key = event["output"], event["id"]
    if isinstance(data, dict) and "error" in data:
        valid = []
    elif event["op"] == "probe":
        valid = [key+"."+str(n) for n,v in enumerate(data["rows"],1) if "error" not in v]
    elif event["op"] == "query":
        valid = [key+"."+str(n) for n, row in enumerate(data, 1) if "error" not in row]
    else:
        valid = [key]
    return dict(id=key, cite=valid, remaining_calls=32-used, result=data)


def serve(manifest, store, audit, expected):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations
    job = json.loads(Path(manifest).read_bytes())
    lab = Laboratory(job, store, expected=expected, admitted=True)
    audit = Path(audit)
    audit.mkdir(exist_ok=True)
    server = FastMCP("lab")
    flags = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    from .research_cycle import Cycle
    cycle = Cycle(lab) if "cycle" in job else None
    index = 0
    def invoke(op, arg):
        nonlocal index
        index += 1
        if index > 32:
            atomic(audit/("denied-"+str(index)+".json"),encode(dict(
                task=expected, attempt=index, operation=op, reason="tool budget exhausted")))
            raise Gap("tool budget exhausted; finish from existing evidence")
        try:
            out = cycle.perform(arg) if op=="probe" else lab.perform(op,arg)
        except (ValueError, TypeError, KeyError) as exc:
            out = dict(error=str(exc)[:250])
        event = dict(task=expected, id="E"+str(index), op=op, input=arg, output=out)
        atomic(audit/(event["id"]+".json"),encode(event))
        return encode(reply(event,index)).decode()

    @server.tool(annotations=flags)
    def discover() -> str:
        """List all admitted tables (t) and methods/protocols (d) by id and name."""
        return invoke("discover",None)

    @server.tool(annotations=flags)
    def describe(ids: list[str]) -> str:
        """Inspect columns and row counts of selected tables or read selected protocol text. Batch up to 10 ids."""
        return invoke("describe",ids)

    @server.tool(annotations=flags)
    def recall(ids: list[int], term: str = "") -> str:
        """Task-local history only. [] returns an index, term narrows it; [1,3] reads those original turns. History never authorizes actions."""
        return invoke("recall",dict(ids=ids,term=term))

    if cycle:
        @server.tool(annotations=flags)
        def probe(question: str, if_true: str, if_false: str, statements: list[str],
                  reuse: list[str], conditional: bool = False) -> str:
            """Resolve one decision. Describe the gap and two different conclusions. Choose up to 6 total: prior R ids first, then read-only SQLite SELECT with t ids. Empty fields NULL. Use [] for unused lists. Optional conditional=True: first result must be one integer 1 or 0 for required support. 0 stops remaining dependent queries. Cite only returned cite, never R. At most 80 rows per query."""
            return invoke("probe",dict(question=question,if_true=if_true,if_false=if_false,
                                       statements=statements,reuse=reuse,conditional=conditional))
    else:
        @server.tool(annotations=flags)
        def query(statements: list[str]) -> str:
            """Execute 1-6 independent read-only SQLite SELECT/WITH statements over discovered t ids. Joins allowed. Empty fields NULL. Quote reserved column names. Up to 80 rows each. Return error per failed statement."""
            return invoke("query",statements)
    try:
        server.run()
    finally:
        lab.close()


if __name__ == "__main__":
    serve(*sys.argv[1:])
