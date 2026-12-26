#!/usr/bin/env python3
"""Read the mesh logger's records (data/*.jsonl*) and answer questions about them.

    meshlog.py nodes [--hours 24 | --all]          nodes heard lately, with what is known about each
    meshlog.py node NODE [--hours 24] [-n 20]      one node in full, and its latest packets
    meshlog.py packets [--from NODE] [--port P] [--hours 6] [-n 40] [--own]
                                                   received packets, one per line
    meshlog.py plot NODE [--hours 48] [-o FILE]    figures of a node's broadcasts (plots.py)
    meshlog.py export WHAT [--from NODE] [--hours N] [--format csv|jsonl] [-o FILE]
                                                   WHAT: packets device environment stats position nodes events
    meshlog.py ask [--dest home] ITEM...           ask a node over LoRa, through the logger
                                                   ITEM: device env stats trace meta conn config-lora config-device
                                                   config-power config-position config-display module-telemetry module-neighbor
    meshlog.py status                              the logger, the connection, the record files
    meshlog.py view [--port 8765] [--no-browser]   serve meshlog.html and data/ on this machine only, and open it
    meshlog.py refresh                             have the logger fetch the node table now

NODE is an id (!0123abcd), a short or long name, or an alias from local.py. Times: --hours N, or
--since / --until 'YYYY-MM-DD[ HH:MM]'. Runs under the system Python.
"""
import argparse
import csv
import datetime
import json
import socket
import sys

import local
import store

RX = ['rx_snr', 'rx_rssi', 'hop_start', 'hop_limit', 'hops', 'relay', 'path', 'via_mqtt']


def when(r):
    """When the node received the packet: its own receive time (a packet can wait in the node for a client)"""
    if r.get('rx_time'):
        return datetime.datetime.fromtimestamp(r['rx_time']).astimezone()
    return r['_t']


def radio(r):
    """How a packet arrived: hops used, and whether the copy came from the sender itself"""
    out = {k: r.get(k) for k in ('rx_snr', 'rx_rssi', 'hop_start', 'hop_limit', 'via_mqtt')}
    if 'hop_start' in r:
        out['hops'] = r['hop_start'] - r.get('hop_limit', 0)
    if 'relay_node' in r and r['from'].startswith('!'):
        out['relay'] = f"{r['relay_node']:02x}"
        out['path'] = 'direct' if r['relay_node'] == int(r['from'][-2:], 16) else 'relayed'
    return out


def age(t):
    s = (store.now() - t).total_seconds()
    return f'{s:.0f} s' if s < 120 else f'{s / 60:.0f} min' if s < 7200 else f'{s / 3600:.1f} h' if s < 172800 else f'{s / 86400:.1f} d'


def span(seconds):
    d, rest = divmod(int(seconds), 86400)
    return f'{d}d{rest // 3600:02d}h' if d else f'{rest // 3600}h{rest % 3600 // 60:02d}m'


def clock(t):
    return t.strftime('%m-%d %H:%M:%S')


class Mesh:
    """The records replayed: what is known about each node, and the packets of the chosen period"""

    def __init__(self, since=None, until=None):
        self.nodes, self.packets, self.events, self.own = {}, [], [], '!%08x' % local.NODE
        for r in store.records(until=until):
            k = r['k']
            if k == 'node':
                n = self.node(r['id'])
                for key in ('user', 'position', 'hops_away', 'is_favorite', 'via_mqtt'):
                    if key in r:
                        n[key] = r[key]
                if 'device_metrics' in r and 'device' not in n:
                    n['device'] = r['device_metrics']
                if r.get('last_heard') and r['id'] != self.own:
                    t = datetime.datetime.fromtimestamp(r['last_heard']).astimezone()
                    if 'heard' not in n or t > n['heard']:
                        n['heard'], n['rx'] = t, {'rx_snr': r.get('snr'), 'hops': r.get('hops_away')}
            elif k == 'packet':
                r['_when'] = when(r)
                self.learn(r)
                if not since or r['_when'] >= since:
                    self.packets.append(r)
            elif k == 'event' and (not since or r['_t'] >= since):
                self.events.append(r)
        self.packets.sort(key=lambda r: r['_when'])

    def node(self, ident):
        return self.nodes.setdefault(ident, {'id': ident})

    def learn(self, r):
        n, d = self.node(r['from']), r.get('decoded', {})
        if 'rx_snr' in r or 'rx_rssi' in r:
            if 'heard' not in n or r['_when'] >= n['heard']:
                n['heard'], n['rx'] = r['_when'], radio(r)
        for key, name in (('user', 'user'), ('position', 'position')):
            if key in d:
                n[name], n[name + '_at'] = d[key], r['_when']
        for key, name in (('device_metrics', 'device'), ('environment_metrics', 'environment'), ('local_stats', 'stats')):
            if key in d.get('telemetry', {}):
                n[name], n[name + '_at'] = d['telemetry'][key], r['_when']

    def find(self, text):
        """A node id from an id, an alias or a name"""
        t = text.lower()
        if t in local.ALIASES:
            return local.ALIASES[t]
        if len(t.lstrip('!')) == 8 and all(c in '0123456789abcdef' for c in t.lstrip('!')):
            return '!' + t.lstrip('!')
        names = {i: [n.get('user', {}).get(k, '').lower() for k in ('short_name', 'long_name')] for i, n in self.nodes.items()}
        hits = [i for i, v in names.items() if t in v] or [i for i, v in names.items() if any(t in x for x in v)]
        if len(hits) != 1:
            sys.exit(f'{text!r}: ' + ('no such node' if not hits else 'several nodes: ' + ' '.join(self.label(i) for i in hits)))
        return hits[0]

    def label(self, ident):
        return self.nodes.get(ident, {}).get('user', {}).get('short_name') or ident


def summary(r):
    """One packet's content in a few words"""
    if 'encrypted' in r:
        return f"not decodable, {r['encrypted']} bytes, channel hash {r.get('channel', 0)}"
    d = r.get('decoded', {})
    t = d.get('telemetry', {})
    if 'device_metrics' in t:
        m = t['device_metrics']
        return (f"battery {m.get('battery_level', '?')} % {m.get('voltage', 0):.3f} V, channel {m.get('channel_utilization', 0):.1f} %, "
                f"airtime {m.get('air_util_tx', 0):.2f} %, up {span(m.get('uptime_seconds', 0))}")
    if 'environment_metrics' in t:
        m = t['environment_metrics']
        parts = [('temperature', '{:.1f} °C'), ('relative_humidity', '{:.0f} %RH'), ('barometric_pressure', '{:.1f} hPa'),
                 ('gas_resistance', 'gas {:.0f}'), ('iaq', 'IAQ {}')]
        return ', '.join(f.format(m[k]) for k, f in parts if k in m)
    if 'local_stats' in t:
        m = t['local_stats']
        return (f"sent {m.get('num_packets_tx', 0)}, received {m.get('num_packets_rx', 0)} ({m.get('num_packets_rx_bad', 0)} bad, "
                f"{m.get('num_rx_dupe', 0)} repeats), relayed {m.get('num_tx_relay', 0)}, nodes {m.get('num_online_nodes', 0)}/"
                f"{m.get('num_total_nodes', 0)}, noise {m.get('noise_floor', '?')} dBm, up {span(m.get('uptime_seconds', 0))}")
    if t:
        return 'telemetry: ' + ', '.join(k for k in t if k != 'time')
    if 'position' in d:
        p = d['position']
        return (f"{p.get('latitude_i', 0) / 1e7:.5f}, {p.get('longitude_i', 0) / 1e7:.5f}, {p.get('altitude', '?')} m"
                if 'latitude_i' in p else 'position without coordinates')
    if 'user' in d:
        u = d['user']
        return f"{u.get('long_name', '')} / {u.get('short_name', '')}, {u.get('hw_model', '?')}, {u.get('role', 'CLIENT')}"
    if 'text' in d:
        return json.dumps(d['text'], ensure_ascii=False)
    if 'trace' in d:
        tr = d['trace']
        return f"route {' > '.join(tr['route']) or 'direct'}, SNR there {tr['snr_towards']}, back {tr['snr_back']}"
    if 'routing' in d:
        return f"routing: {d['routing'].get('error_reason', 'NONE')}"
    if 'admin' in d:
        return f"admin: {d['admin'].get('variant')} {d['admin'].get('section') or ''}".strip()
    return f"{d.get('size', 0)} bytes"


def port(r):
    return 'ENCRYPTED' if 'encrypted' in r else r.get('decoded', {}).get('portnum', '?').removesuffix('_APP')


def signal(x):
    if x.get('rx_snr') is None and x.get('rx_rssi') is None:
        return ''
    out = f"SNR {x.get('rx_snr', 0):+.2f}" + (f" RSSI {x['rx_rssi']}" if x.get('rx_rssi') is not None else '')
    if x.get('hops') is not None:
        out += f", {x['hops']} hops" if x['hops'] else ', 0 hops'
    if x.get('path'):
        out += f", {x['path']}" + (f" by {x['relay']}" if x['path'] == 'relayed' else '')
    return out + (', via MQTT' if x.get('via_mqtt') else '')


def table(rows, header):
    widths = [max(len(str(c)) for c in col) for col in zip(header, *rows)]
    for row in [header, *rows]:
        print('  '.join(str(c).ljust(w) for c, w in zip(row, widths)).rstrip())


def period(args, default_hours):
    def parse(text):
        return datetime.datetime.fromisoformat(text).astimezone()
    since = parse(args.since) if args.since else store.now() - datetime.timedelta(hours=args.hours or default_hours)
    return since, parse(args.until) if args.until else None


def packet_line(mesh, r):
    return f"{clock(r['_when'])}  {mesh.label(r['from']):<9} > {mesh.label(r['to']):<9} {port(r):<10} {summary(r)}" + \
        (f"   [{signal(radio(r))}]" if signal(radio(r)) else '')


# ---- commands
def cmd_nodes(args):
    since, until = period(args, 24)
    mesh = Mesh(until=until)
    rows = []
    for n in sorted(mesh.nodes.values(), key=lambda n: n.get('heard', datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)), reverse=True):
        own = n['id'] == mesh.own
        if not (args.all or own or ('heard' in n and n['heard'] >= since)):
            continue
        u, rx, m, p = n.get('user', {}), n.get('rx', {}), n.get('device', {}), n.get('position', {})
        rows.append([n['id'], u.get('short_name', ''), u.get('long_name', ''), u.get('hw_model', ''), u.get('role', 'CLIENT') if u else '',
                     'this node' if own else age(n['heard']) + ' ago' if 'heard' in n else 'never',
                     '' if rx.get('hops') is None else rx['hops'], '' if rx.get('rx_snr') is None else f"{rx['rx_snr']:+.2f}",
                     rx.get('rx_rssi') or '', f"{m['battery_level']} %" if 'battery_level' in m else '',
                     f"{m['voltage']:.2f} V" if 'voltage' in m else '', 'yes' if 'latitude_i' in p else ''])
    table(rows, ['ID', 'SHORT', 'LONG NAME', 'HARDWARE', 'ROLE', 'HEARD', 'HOPS', 'SNR', 'RSSI', 'BATTERY', 'VOLTAGE', 'POSITION'])
    print(f"\n{len(rows)} of {len(mesh.nodes)} known nodes" + ('' if args.all else f", heard since {clock(since)}"))


def cmd_node(args):
    since, until = period(args, 24)
    mesh = Mesh(since, until)
    ident = mesh.find(args.node)
    n = mesh.nodes.get(ident, {'id': ident})
    u, p = n.get('user', {}), n.get('position', {})
    print(f"{ident}  {u.get('long_name', '(no name known)')} / {u.get('short_name', '')}")
    print(f"  hardware {u.get('hw_model', '?')}, role {u.get('role', 'CLIENT')}" + (', favourite' if n.get('is_favorite') else ''))
    if 'heard' in n:
        print(f"  last heard {clock(n['heard'])} ({age(n['heard'])} ago)  {signal(n.get('rx', {}))}")
    if 'latitude_i' in p:
        print(f"  position {p['latitude_i'] / 1e7:.5f}, {p['longitude_i'] / 1e7:.5f}, {p.get('altitude', '?')} m ({p.get('location_source', '?')})")
    for name, title in (('device', 'device'), ('environment', 'environment'), ('stats', 'counters')):
        if name in n:
            at = f" ({clock(n[name + '_at'])})" if name + '_at' in n else ' (from the node table)'
            print(f"  {title}{at}: " + ', '.join(f'{k} {round(v, 3) if isinstance(v, float) else v}' for k, v in n[name].items()))
    mine = [r for r in mesh.packets if r['from'] == ident]
    print(f"\n{len(mine)} packets from it since {clock(since)}" + (f', the last {args.n}:' if len(mine) > args.n else ':'))
    for r in mine[-args.n:]:
        print('  ' + packet_line(mesh, r))


def cmd_packets(args):
    since, until = period(args, 6)
    mesh = Mesh(since, until)
    src = mesh.find(args.source) if args.source else None
    rows = [r for r in mesh.packets
            if (src is None and (args.own or r['from'] != mesh.own) or r['from'] == src)
            and (not args.port or args.port.lower() in port(r).lower() or args.port.lower() in summary(r).split(':')[0])]
    for r in rows[-args.n:]:
        print(packet_line(mesh, r))
    print(f"\n{len(rows)} packets since {clock(since)}" + (f', the last {args.n} shown' if len(rows) > args.n else '')
          + ('' if args.own or src else f" (without {mesh.label(mesh.own)}'s own status; --own shows it)"))


def cmd_export(args):
    since, until = period(args, 24 * 365 * 20)
    mesh = Mesh(since, until)
    src = mesh.find(args.source) if args.source else None
    rows = []
    if args.what == 'nodes':
        for n in mesh.nodes.values():
            u, rx, m, p = n.get('user', {}), n.get('rx', {}), n.get('device', {}), n.get('position', {})
            rows.append({'id': n['id'], 'short_name': u.get('short_name'), 'long_name': u.get('long_name'), 'hw_model': u.get('hw_model'),
                         'role': u.get('role'), 'heard': n['heard'].isoformat(timespec='seconds') if 'heard' in n else None,
                         'hops': rx.get('hops'), 'rx_snr': rx.get('rx_snr'), 'rx_rssi': rx.get('rx_rssi'),
                         'battery_level': m.get('battery_level'), 'voltage': m.get('voltage'),
                         'latitude': p['latitude_i'] / 1e7 if 'latitude_i' in p else None,
                         'longitude': p['longitude_i'] / 1e7 if 'longitude_i' in p else None, 'altitude': p.get('altitude')})
    elif args.what == 'events':
        rows = [{'time': r['t'], 'event': r.get('event'), 'detail': json.dumps({k: v for k, v in r.items() if k not in ('t', 'k', 'event', '_t')})}
                for r in mesh.events]
    else:
        pick = {'device': 'device_metrics', 'environment': 'environment_metrics', 'stats': 'local_stats'}.get(args.what)
        for r in mesh.packets:
            if src and r['from'] != src:
                continue
            d = r.get('decoded', {})
            values = d.get('telemetry', {}).get(pick) if pick else d.get('position') if args.what == 'position' else {}
            if values is None:
                continue
            row = {'time': r['_when'].isoformat(timespec='seconds'), 'from': r['from'], 'name': mesh.label(r['from']), 'to': r['to'],
                   'id': r.get('id'), 'port': port(r), 'channel': r.get('channel', 0), **{k: radio(r).get(k) for k in RX}}
            rows.append({**row, 'size': r.get('encrypted', d.get('size')), 'content': summary(r)} if args.what == 'packets' else {**row, **values})
    cols = list(dict.fromkeys(k for row in rows for k in row))
    out = open(args.out, 'w', newline='') if args.out else sys.stdout
    if args.format == 'jsonl':
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + '\n')
    else:
        w = csv.DictWriter(out, cols)
        w.writeheader()
        w.writerows(rows)
    if args.out:
        out.close()
        print(f'{len(rows)} rows, {len(cols)} columns -> {args.out}')


def logger(request, timeout=10):
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(timeout)
        s.connect(str(store.SOCKET))
    except OSError:
        sys.exit('the logger is not running (start.sh)')
    s.sendall(json.dumps(request).encode() + b'\n')
    return json.loads(s.makefile().readline())


def cmd_ask(args):
    mesh = Mesh()
    dest = mesh.find(args.dest)
    for item in args.items:
        a = logger({'cmd': 'ask', 'item': item, 'dest': dest, 'wait': args.wait}, timeout=args.wait + 60)
        head = f"{item} from {args.dest} ({dest})"
        if 'error' in a and 'data' not in a:
            print(f"{head}: {a['error']}" + (' (the request was acknowledged)' if a.get('acknowledged') else ''))
            continue
        print(f"{head}, answered in {a['seconds']} s  [{signal(a.get('radio', {}))}]")
        data = a['data'].get('data', a['data']) if isinstance(a['data'], dict) else a['data']
        if item == 'trace':
            there, back = [mesh.label(i) for i in data['route']], [mesh.label(i) for i in data['route_back']]
            print(f"  there: {' > '.join(['here', *there, args.dest])}, SNR at each receiver {data['snr_towards']} dB")
            print(f"  back:  {' > '.join([args.dest, *back, 'here'])}, SNR at each receiver {data['snr_back']} dB")
            continue
        for k, v in (data.items() if isinstance(data, dict) else [('', data)]):
            if isinstance(v, dict):
                print(f'  {k}: ' + ', '.join(f'{a} {round(b, 3) if isinstance(b, float) else b}' for a, b in v.items()))
            else:
                print(f'  {k}: {v}')


def cmd_status(args):
    try:
        s = logger({'cmd': 'status'})
        print(f"logger running (pid {s['pid']}), " + (f"connected to {local.NAME} at {s['host']} since {s.get('since', '?')}" if s['connected']
              else f"NOT connected to {s['host']}"))
        print(f"  firmware {s.get('firmware', '?')}, boot count {s.get('boots', '?')}, last message {s['last_message_s']} s ago, "
              f"{s['records']} records written by this run")
    except SystemExit as e:
        print(e)
    for path in store.files():
        print(f'  {path.name:<22} {path.stat().st_size / 1024:8.1f} KB')


def cmd_refresh(args):
    print(logger({'cmd': 'table'}))


def cmd_plot(args):
    import plots
    since, until = period(args, 48)
    mesh = Mesh(since, until)
    print(plots.draw(mesh, mesh.find(args.node), since, args.out))


def cmd_view(args):
    """A web server for this machine only: the viewer page, the list of record files, and the files themselves.
    A request may name a byte to start from, so the page fetches only what was appended since it last looked."""
    import http.server
    import pathlib
    import webbrowser
    page = pathlib.Path(__file__).resolve().with_name('meshlog.html')

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split('?')[0]
            if self.headers.get('Host') not in (f'127.0.0.1:{args.port}', f'localhost:{args.port}'):
                return self.reply(403, b'forbidden', 'text/plain')   # a page elsewhere must not reach this through a made-up name
            files = {p.name: p for p in store.files()}
            if path in ('/', '/meshlog.html'):
                return self.reply(200, page.read_bytes(), 'text/html; charset=utf-8')
            if path == '/data/index.json':
                listing = [{'name': n, 'size': p.stat().st_size, 'mtime': p.stat().st_mtime} for n, p in files.items()]
                return self.reply(200, json.dumps(listing).encode(), 'application/json')
            name = path.removeprefix('/data/')
            if not path.startswith('/data/') or name not in files:   # only the record files, by their exact names
                return self.reply(404, b'not found', 'text/plain')
            body, start = files[name].read_bytes(), 0
            unit, _, first = self.headers.get('Range', '').partition('=')
            if unit == 'bytes' and first.endswith('-') and first[:-1].isdigit():
                start = int(first[:-1])
                if start >= len(body):
                    return self.reply(416, b'', 'application/octet-stream', {'Content-Range': f'bytes */{len(body)}'})
                return self.reply(206, body[start:], 'application/octet-stream',
                                  {'Content-Range': f'bytes {start}-{len(body) - 1}/{len(body)}'})
            self.reply(200, body, 'application/octet-stream')

        def reply(self, code, body, kind, headers=None):
            self.send_response(code)
            for k, v in {'Content-Type': kind, 'Content-Length': len(body), 'Cache-Control': 'no-store', **(headers or {})}.items():
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    try:
        server = http.server.ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    except OSError as e:
        sys.exit(f'port {args.port} cannot be used ({e.strerror}); a viewer may already be running, or pick another with --port')
    url = f'http://127.0.0.1:{args.port}/'
    print(f'viewer at {url} (this machine only; Ctrl-C stops it)')
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)

    def add(name, fn, *extra):
        p = sub.add_parser(name)
        p.set_defaults(fn=fn)
        if name not in ('ask', 'status', 'refresh', 'view'):
            p.add_argument('--hours', type=float)
            p.add_argument('--since')
            p.add_argument('--until')
        return p
    add('nodes', cmd_nodes).add_argument('--all', action='store_true')
    p = add('node', cmd_node)
    p.add_argument('node')
    p.add_argument('-n', type=int, default=20)
    p = add('packets', cmd_packets)
    p.add_argument('--from', dest='source')
    p.add_argument('--port')
    p.add_argument('--own', action='store_true')
    p.add_argument('-n', type=int, default=40)
    p = add('plot', cmd_plot)
    p.add_argument('node')
    p.add_argument('-o', '--out')
    p = add('export', cmd_export)
    p.add_argument('what', choices=['packets', 'device', 'environment', 'stats', 'position', 'nodes', 'events'])
    p.add_argument('--from', dest='source')
    p.add_argument('--format', choices=['csv', 'jsonl'], default='csv')
    p.add_argument('-o', '--out')
    p = add('ask', cmd_ask)
    p.add_argument('items', nargs='+')
    p.add_argument('--dest', default='home')
    p.add_argument('--wait', type=float, default=45)
    add('status', cmd_status)
    add('refresh', cmd_refresh)
    p = add('view', cmd_view)
    p.add_argument('--port', type=int, default=8765)
    p.add_argument('--no-browser', action='store_true')
    args = ap.parse_args()
    args.fn(args)


if __name__ == '__main__':
    main()
