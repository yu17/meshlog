#!/usr/bin/env python3
"""Stay connected to the host's node over Wi-Fi and record what it delivers.

    ../.venv/bin/python logger.py        (normally started by start.sh as the user unit mesh-log)

Records go to data/YYYY-MM.jsonl, one JSON object per line (store.py). Kinds:

  packet   every packet the node hands over: what it received over LoRa (broadcasts and packets to
           itself, each once, with signal, hops and relay byte) and its own status (device metrics
           every minute, counters every 15 minutes). Payloads are decoded where the port is known.
  node     an entry of the node's table, written when it differs from the last one written: at each
           connection and at the hourly refresh.
  event    start and stop of the logger, connect, disconnect, a restart of the node (its boot count
           changed), notices from the node.
  request, answer   what was asked through `meshlog.py ask`, and what came back.

Never written: the node's settings and channels (they hold the keys), and from admin answers
anything but the harmless sections. Nothing is sent to the mesh unless `meshlog.py ask` asks.

The node serves one network client, so every request to the mesh goes through this process: it
listens on a Unix socket (store.SOCKET) for one JSON line per connection, answered with one line.
No HTTP request is ever made: one that coincided with a new connection restarted the node
(notes/studies/meshtastic-behaviour.md).
"""
import contextlib
import json
import os
import signal
import socketserver
import threading
import time

import google.protobuf.json_format as jf
import meshtastic.tcp_interface
from meshtastic.protobuf import admin_pb2, mesh_pb2, portnums_pb2, telemetry_pb2

import local
import store

BROADCAST = 0xffffffff
ONLY_NODES = 69421     # asks the node for its table alone (SPECIAL_NONCE_ONLY_NODES in the firmware)
SILENT = 200           # s without a message: the link is dead (the node's own status comes every 60 s)
TABLE_EVERY = 3600     # s between refreshes of the node table
GAP, TRACE_GAP = 4, 31  # s after a request before the next; the node refuses a second route trace within 30 s

PAYLOADS = {'TELEMETRY_APP': ('telemetry', telemetry_pb2.Telemetry), 'POSITION_APP': ('position', mesh_pb2.Position),
            'NODEINFO_APP': ('user', mesh_pb2.User), 'ROUTING_APP': ('routing', mesh_pb2.Routing),
            'NEIGHBORINFO_APP': ('neighbors', mesh_pb2.NeighborInfo), 'WAYPOINT_APP': ('waypoint', mesh_pb2.Waypoint)}
TELEMETRY = {'device': 'device_metrics', 'env': 'environment_metrics', 'stats': 'local_stats'}
CONFIG = {'config-lora': 'LORA_CONFIG', 'config-device': 'DEVICE_CONFIG', 'config-power': 'POWER_CONFIG',
          'config-position': 'POSITION_CONFIG', 'config-display': 'DISPLAY_CONFIG'}
MODULE = {'module-telemetry': 'TELEMETRY_CONFIG', 'module-neighbor': 'NEIGHBORINFO_CONFIG'}
OPEN_CONFIG = {'device', 'position', 'power', 'lora', 'display'}   # settings sections without keys or passwords
ITEMS = [*TELEMETRY, 'trace', 'meta', 'conn', *CONFIG, *MODULE]


def ident(num):
    return '^all' if num == BROADCAST else f'!{num:08x}'


def as_dict(msg, defaults=False):
    return jf.MessageToDict(msg, preserving_proto_field_name=True, always_print_fields_with_no_presence=defaults)


def route_view(r):
    """A route trace with node ids, and the SNR values in dB (they travel in quarter dB)"""
    return {'route': [ident(n) for n in r.route], 'snr_towards': [v / 4 for v in r.snr_towards],
            'route_back': [ident(n) for n in r.route_back], 'snr_back': [v / 4 for v in r.snr_back]}


def admin_view(m):
    """What may be kept of an admin message: which it is, and its content only where that holds no secret"""
    which = m.WhichOneof('payload_variant')
    out = {'variant': which}
    if which == 'get_device_metadata_response':
        out['data'] = as_dict(m.get_device_metadata_response)
    elif which == 'get_device_connection_status_response':
        out['data'] = as_dict(m.get_device_connection_status_response)
        out['data'].get('bluetooth', {}).pop('pin', None)
    elif which in ('get_config_response', 'get_module_config_response'):
        section = getattr(m, which).WhichOneof('payload_variant')
        out['section'] = section
        if section and (section in OPEN_CONFIG if which == 'get_config_response' else section != 'mqtt'):
            out['data'] = as_dict(getattr(getattr(m, which), section), defaults=True)
    return out


def packet_record(p):
    """A mesh packet as the node delivered it, with the payload decoded where the port is known"""
    r = as_dict(p)
    r['from'], r['to'] = ident(getattr(p, 'from')), ident(p.to)
    r.pop('public_key', None)
    if p.WhichOneof('payload_variant') == 'encrypted':
        r['encrypted'] = len(p.encrypted)   # not decodable here: only its size; "channel" is the channel hash
        return r
    d = r.setdefault('decoded', {})
    port, payload = d.get('portnum', 'UNKNOWN_APP'), p.decoded.payload
    d['size'] = len(payload)
    try:
        if port == 'TEXT_MESSAGE_APP':
            d['text'] = payload.decode('utf8', 'replace')
        elif port == 'TRACEROUTE_APP':
            m = mesh_pb2.RouteDiscovery()
            m.ParseFromString(payload)
            d['trace'] = route_view(m)
        elif port == 'ADMIN_APP':
            m = admin_pb2.AdminMessage()
            m.ParseFromString(payload)
            d['admin'] = admin_view(m)
        elif port in PAYLOADS:
            key, cls = PAYLOADS[port]
            m = cls()
            m.ParseFromString(payload)
            d[key] = as_dict(m)
            if key == 'user':
                d[key].pop('macaddr', None)
        else:
            return r   # a port without a decoder here: the payload stays, base64
        d.pop('payload', None)
    except Exception as e:   # a payload that does not parse stays as it came (never an admin one)
        d['undecoded'] = type(e).__name__
        if port == 'ADMIN_APP':
            d.pop('payload', None)
    return r


def node_record(n):
    r = as_dict(n)
    r.pop('num', None)
    r.get('user', {}).pop('macaddr', None)
    return {'id': ident(n.num), **r}


class Node(meshtastic.tcp_interface.TCPInterface):
    """The library's TCP client, with every message from the node passed to the logger first"""

    @classmethod
    def open(cls, host, on_message):
        node = cls.__new__(cls)
        node.on_message, node.link_lost = on_message, threading.Event()
        try:
            node.__init__(host)
        except BaseException:
            with contextlib.suppress(Exception):
                node.close()
            raise
        return node

    def _handleFromRadio(self, fromRadioBytes):
        try:
            self.on_message(bytes(fromRadioBytes))
        except Exception as e:   # recording must not break the client
            print(f'record failed: {type(e).__name__}: {e}', flush=True)
        return super()._handleFromRadio(fromRadioBytes)

    def _reconnect(self):
        """The library would reconnect by itself; the logger does it, so that it is on record"""
        self.link_lost.set()
        self._wantExit = True


class Logger:
    def __init__(self):
        self.out = store.Writer()
        self.stop, self.asking = threading.Event(), threading.Lock()
        self.node, self.table, self.boots, self.info = None, {}, None, {}
        self.last_message = self.next_ask = self.next_trace = time.monotonic()
        for r in store.records(since=store.now().replace(day=1, hour=0, minute=0, second=0), kinds={'event'}):
            if r.get('event') == 'connect':
                self.boots = r.get('boots')

    # ---- what the node sends
    def message(self, raw):
        self.last_message = time.monotonic()
        fr = mesh_pb2.FromRadio()
        fr.ParseFromString(raw)
        kind = fr.WhichOneof('payload_variant')
        if kind == 'packet':
            self.out.write('packet', **packet_record(fr.packet))
        elif kind == 'node_info':
            r = node_record(fr.node_info)
            if self.table.get(r['id']) != r:
                self.table[r['id']] = r
                self.out.write('node', **r)
        elif kind == 'queueStatus' and fr.queueStatus.res:
            self.out.write('event', event='queue', **as_dict(fr.queueStatus))
        elif kind == 'clientNotification':
            self.out.write('event', event='notice', message=fr.clientNotification.message)
        elif kind == 'rebooted' and fr.rebooted:
            self.out.write('event', event='rebooted')
        # settings, channels, the file list and log lines are not recorded

    # ---- the connection
    def run(self):
        self.out.write('event', event='start', host=local.HOST)
        delay, failure = 5, None
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                node = Node.open(local.HOST, self.message)
            except Exception as e:
                error = f'{type(e).__name__}: {e}'
                if error != failure:   # one record per kind of failure, not one per attempt
                    failure = error
                    self.out.write('event', event='connect-failed', error=error)
                    print(f'connect failed: {error}', flush=True)
                self.stop.wait(delay)
                delay = min(delay * 2, 120)
                continue
            failure, reason = None, 'stop'
            try:
                if node.myInfo.my_node_num != local.NODE:
                    self.out.write('event', event='wrong-node', node=ident(node.myInfo.my_node_num))
                    print(f'{local.HOST} is {ident(node.myInfo.my_node_num)}, not {local.NAME}', flush=True)
                    delay, reason = 120, 'wrong node'
                    raise ConnectionError('wrong node')
                boots = node.myInfo.reboot_count
                self.info = {'node': ident(local.NODE), 'firmware': node.metadata.firmware_version, 'boots': boots,
                             'since': store.now().isoformat(timespec='seconds')}
                if self.boots is not None and boots != self.boots:
                    self.out.write('event', event='restart', boots=boots, was=self.boots)
                self.boots = boots
                self.out.write('event', event='connect', **{k: self.info[k] for k in ('node', 'firmware', 'boots')},
                               table=node.myInfo.nodedb_count, seconds=round(time.monotonic() - started, 1))
                print(f'connected to {local.NAME}, boot count {boots}', flush=True)
                self.node, delay, table_at = node, 5, time.monotonic()
                while not self.stop.wait(5):
                    if node.link_lost.is_set():
                        reason = 'closed by the node'
                        break
                    if time.monotonic() - self.last_message > SILENT:
                        reason = f'silent for {SILENT} s'
                        break
                    if time.monotonic() - table_at > TABLE_EVERY:
                        self.refresh_table()
                        table_at = time.monotonic()
            except ConnectionError:
                pass
            finally:
                self.node = None
                with contextlib.suppress(Exception):
                    node.close()
                if reason != 'wrong node':
                    self.out.write('event', event='disconnect', reason=reason, seconds=round(time.monotonic() - started))
                    print(f'disconnected: {reason}', flush=True)
            self.stop.wait(delay)
        self.out.write('event', event='stop')

    def refresh_table(self):
        ask = mesh_pb2.ToRadio()
        ask.want_config_id = ONLY_NODES
        self.node._sendToRadio(ask)

    # ---- requests from meshlog.py
    def command(self, req):
        cmd = req.get('cmd')
        if cmd == 'status':
            return {'connected': self.node is not None, **self.info, 'host': local.HOST, 'pid': os.getpid(),
                    'last_message_s': round(time.monotonic() - self.last_message), 'records': self.out.count,
                    'file': str(self.out.path)}
        if cmd == 'table':
            if self.node is None:
                return {'error': 'not connected to the node'}
            self.refresh_table()
            return {'ok': True}
        if cmd == 'ask':
            return self.ask(req['item'], req['dest'], float(req.get('wait', 45)))
        return {'error': f'unknown command {cmd!r}'}

    def ask(self, item, dest, wait):
        if item not in ITEMS:
            return {'error': f'unknown item {item!r}; known: {" ".join(ITEMS)}'}
        with self.asking:
            node = self.node
            if node is None:
                return {'error': 'not connected to the node'}
            pause = max(self.next_ask, self.next_trace if item == 'trace' else 0) - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            done, answer = threading.Event(), {}

            def on_response(p):
                d = p['decoded']
                if d['portnum'] == 'ROUTING_APP':
                    if d['routing']['errorReason'] == 'NONE':
                        answer['acknowledged'] = True   # the answer itself follows
                        return
                    answer['error'] = d['routing']['errorReason']
                elif d['portnum'] == 'ADMIN_APP':
                    answer['data'] = admin_view(d['admin']['raw'])
                elif d['portnum'] == 'TRACEROUTE_APP':
                    m = mesh_pb2.RouteDiscovery()
                    m.ParseFromString(d['payload'])
                    answer['data'] = route_view(m)
                else:
                    m = telemetry_pb2.Telemetry()
                    m.ParseFromString(d['payload'])
                    answer['data'] = as_dict(m)
                answer['radio'] = {k: p[c] for k, c in (('rx_snr', 'rxSnr'), ('rx_rssi', 'rxRssi'), ('hop_start', 'hopStart'),
                                                         ('hop_limit', 'hopLimit'), ('relay_node', 'relayNode')) if c in p}
                done.set()

            sent = time.monotonic()
            if item in TELEMETRY:
                m = telemetry_pb2.Telemetry()
                getattr(m, TELEMETRY[item]).SetInParent()
                packet = node.sendData(m, dest, portNum=portnums_pb2.PortNum.TELEMETRY_APP, wantResponse=True, onResponse=on_response)
            elif item == 'trace':
                packet = node.sendData(mesh_pb2.RouteDiscovery(), dest, portNum=portnums_pb2.PortNum.TRACEROUTE_APP,
                                       wantResponse=True, onResponse=on_response)
                self.next_trace = time.monotonic() + TRACE_GAP
            else:
                m = admin_pb2.AdminMessage()
                if item == 'meta':
                    m.get_device_metadata_request = True
                elif item == 'conn':
                    m.get_device_connection_status_request = True
                elif item in CONFIG:
                    m.get_config_request = admin_pb2.AdminMessage.ConfigType.Value(CONFIG[item])
                else:
                    m.get_module_config_request = admin_pb2.AdminMessage.ModuleConfigType.Value(MODULE[item])
                packet = node.getNode(dest, requestChannels=False)._sendAdmin(m, wantResponse=True, onResponse=on_response)
            rid = getattr(packet, 'id', None)
            self.out.write('request', item=item, dest=dest, id=rid)
            if not done.wait(wait):
                answer['error'] = f'no answer in {wait:.0f} s'
            seconds = round(time.monotonic() - sent, 1)
            self.out.write('answer', item=item, dest=dest, id=rid, seconds=seconds, **answer)
            self.next_ask = time.monotonic() + GAP
            return {'item': item, 'dest': dest, 'seconds': seconds, **answer}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            reply = self.server.logger.command(json.loads(self.rfile.readline()))
        except Exception as e:
            reply = {'error': f'{type(e).__name__}: {e}'}
        self.wfile.write(json.dumps(reply).encode() + b'\n')


def main():
    logger = Logger()
    with contextlib.suppress(FileNotFoundError):
        store.SOCKET.unlink()
    server = socketserver.ThreadingUnixStreamServer(str(store.SOCKET), Handler)
    server.daemon_threads, server.logger = True, logger
    os.chmod(store.SOCKET, 0o600)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: logger.stop.set())
    try:
        logger.run()
    finally:
        with contextlib.suppress(FileNotFoundError):
            store.SOCKET.unlink()


if __name__ == '__main__':
    main()
