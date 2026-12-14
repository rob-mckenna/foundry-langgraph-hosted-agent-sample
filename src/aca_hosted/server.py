"""Run the official Responses host with privacy-safe LangChain tracing."""

import os
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import Any

from azure.ai.agentserver.core import configure_observability
from azure.ai.agentserver.responses.hosting import ResponsesAgentServerHost
from langchain_azure_ai.agents.hosting import ResponsesHostServer
from langchain_azure_ai.agents.hosting import run as hosting_cli


def create_host(graph: Any, *, options: Any = None, store: Any = None) -> ResponsesHostServer:
    # Keep the host's exporter and other instrumentation; its LangChain
    # instrumentor records raw error text even when content recording is off.
    observability = partial(
        configure_observability,
        instrumentation_options={"langchain": {"enabled": False}},
    )
    app = ResponsesAgentServerHost(
        options=options, store=store, configure_observability=observability
    )
    return ResponsesHostServer(graph, app=app, options=options)


def main(argv: Sequence[str] | None = None) -> None:
    parser = hosting_cli._parser()
    args = parser.parse_args(argv)
    if args.protocol != "responses":
        parser.error("only the responses protocol is supported")
    config_path = Path(args.config).resolve()
    try:
        graphs = hosting_cli._read_graphs(config_path)
        _, target = hosting_cli._select_graph(graphs, args.agent)
        graph = hosting_cli._load_graph(target, config_path.parent)
        options = hosting_cli._server_options(args.option)
        port = args.port if args.port is not None else int(os.environ.get("PORT", "8088"))
        create_host(graph, options=options).run(host=args.host, port=port)
    except (ImportError, OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
