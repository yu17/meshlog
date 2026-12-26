"""The host's node, reached over Wi-Fi, and the short names of the nodes of this mesh.
Copy this file to local.py (not tracked) and fill it in."""
HOST = '192.168.1.50'  # the node's address on the local network, TCP port 4403
NODE = 0x0123abcd      # the node's number; the logger refuses any other node at that address
NAME = 'host'          # what the tools call it
ALIASES = {'host': '!0123abcd', 'home': '!89abcdef'}   # names accepted wherever a node is asked for
