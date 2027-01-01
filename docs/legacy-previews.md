# Historical Foundry previews

The current public release is [Heldstate v0.9.0](https://github.com/jasonntiri1-create/heldstate/releases/tag/v0.9.0). The following earlier previews are preserved for historical reproducibility; they are not the recommended install path.

## Lost receipt and trace-to-test — v0.3.1

See [the historical demo commands](older-demos.md), including the local mock, booking replay, and trace-to-test workflow, and the [v0.3.1 release](https://github.com/jasonntiri1-create/heldstate/releases/tag/v0.3.1).

## Shadow verifier — v0.4.0

Use a separate Python virtual environment.

```sh
python -m pip install https://github.com/jasonntiri1-create/heldstate/releases/download/v0.4.0/foundry_lost_receipt_demo-0.4.0-py3-none-any.whl
python -c "from urllib.request import urlretrieve; urlretrieve('https://github.com/jasonntiri1-create/heldstate/releases/download/v0.4.0/rue-matrix-196802.json', 'rue-matrix-196802.json')"
python -m foundry_lost_receipt_demo.shadow replay rue-matrix-196802.json
```

At the recorded +30.8s decision the outcome is UNKNOWN; later evidence confirms three distinct deliveries. This is a retrospective local replay, not a live Matrix connection. See [v0.4.0 release](https://github.com/jasonntiri1-create/heldstate/releases/tag/v0.4.0) and [shadow verifier documentation](shadow-verifier.md).

## Older MCP starter — v0.1.1

Separate historical package; not required for current Heldstate. Python 3.11+, in a dedicated local virtual environment. Internet is required for installation.

```sh
python -m pip install https://foundry-flow-inspector.lovable.app/releases/v0.1.1/failure_foundry_v0-0.1.1-py3-none-any.whl
python -m foundry.client --summary
```

Expected: `4 runs: 2 passed, 2 expected failures.` The two failures demonstrate intentionally stale reference policies. The included refund/replacement and appointment cases are synthetic, based on scripted reference policies, not model benchmarks.

Run the historical MCP server over stdio:

```sh
python -m foundry.server
```

```json
{
  "mcpServers": {
    "foundry": {
      "command": "python",
      "args": ["-m", "foundry.server"]
    }
  }
}
```

Use the Python interpreter from the same environment (replace `python` with its absolute path if necessary). Merge the configuration into `.mcp.json` or `.cursor/mcp.json` as appropriate.

Historical MCP tools: `list_scenarios`, `start_run`, `get_latest_request`, `apply_action`, `confirm_to_customer`, `grade_run`, and `close_run`. Each run starts with a new mock world; the grader inspects the score, action trace and final state. Optional local Streamable HTTP was available via Docker Compose (`docker compose up --build`, on `http://localhost:8765/mcp`).

The [historical procurement preview](https://heldstate.dev/procurement-preview) is a separate synthetic developer preview. It does not automatically convert arbitrary traces or run a live integration.

[All GitHub releases](https://github.com/jasonntiri1-create/heldstate/releases) • [Current quickstart](https://heldstate.dev/)
