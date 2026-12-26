#!/usr/bin/env bash
# Stop the mesh logger (the records stay in data/). Needed before anything else connects to the node.
systemctl --user stop mesh-log.service 2>/dev/null
systemctl --user reset-failed mesh-log.service 2>/dev/null
echo stopped
