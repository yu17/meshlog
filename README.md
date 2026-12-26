# Mesh logger

`logger.py` stays connected to the host's node fn30 over Wi-Fi (`local.py`) and appends what the
node delivers to `data/YYYY-MM.jsonl`; `meshlog.py` reads those records and sends requests to
other nodes through the logger; `meshlog.html` shows the records in a browser. `logger.py` and
`meshlog.py` carry their own usage text; the description, the record kinds and the commands are in
the surrounding project's `notes/tools.md`, section "The mesh logger".

Setup: copy `local.example.py` to `local.py` and fill in the node's address, number and the node
aliases. `local.py` and `data/` are not tracked. The logger needs the `meshtastic` Python library
(here in `../.venv`, see `start.sh`); everything else runs under the system Python.

    ./start.sh                 # the logger as user unit mesh-log (run again after a host reboot)
    ./stop.sh
    ./meshlog.py status
    ./meshlog.py view          # interactive graphs and tables at http://127.0.0.1:8765/
    ./meshlog.py nodes
    ./meshlog.py node home
    ./meshlog.py ask stats trace

`meshlog.html` opened directly as a file cannot read `data/` by itself: use its "Open folder…"
button, or `meshlog.py view`.

fn30 serves one network client. While the logger runs, nothing else may connect to its port 4403,
and no HTTP request should be sent to the node at all.
