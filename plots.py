"""Figures of one node's broadcasts for `meshlog.py plot`: one small panel per measure on a shared time axis.

One measure per panel (never two scales in one), a 2 px line with a dot per reading, the line broken
where readings are missing, the last value written at the line's end. Signal panels show one dot per
received frame; a frame that arrived as a relayed copy gets the second colour and a square.
"""
import datetime
import statistics

import matplotlib
matplotlib.use('Agg')
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

import store

SURFACE, TEXT, MUTED, GRID = '#ffffff', '#191919', '#666666', '#e6e6e6'
BLUE, ORANGE = '#257de0', '#f47230'   # the first two colours of the palette, in fixed order
PANELS = [  # title, unit, source, key, format of the end label
    ('Battery', '%', 'device_metrics', 'battery_level', '{:.0f} %'),
    ('Voltage', 'V', 'device_metrics', 'voltage', '{:.3f} V'),
    ('Temperature', '°C', 'environment_metrics', 'temperature', '{:.1f} °C'),
    ('Humidity', '%RH', 'environment_metrics', 'relative_humidity', '{:.0f} %RH'),
    ('Pressure', 'hPa', 'environment_metrics', 'barometric_pressure', '{:.1f} hPa'),
    ('Air quality index', 'IAQ', 'environment_metrics', 'iaq', '{:.0f}'),
    ('Channel use', '%', 'device_metrics', 'channel_utilization', '{:.1f} %'),
    ('Noise floor', 'dBm', 'local_stats', 'noise_floor', '{:.0f} dBm'),
    ('Uptime', 'days', 'device_metrics', 'uptime_seconds', '{:.2f} d'),
]


def broken(times, values):
    """The series with a gap inserted where readings are more than three usual intervals apart"""
    if len(times) < 3:
        return times, values
    usual = statistics.median((b - a).total_seconds() for a, b in zip(times, times[1:]))
    t, v = [times[0]], [values[0]]
    for a, b, y in zip(times, times[1:], values[1:]):
        if (b - a).total_seconds() > 3 * max(usual, 60):
            t.append(a + (b - a) / 2)
            v.append(float('nan'))
        t.append(b)
        v.append(y)
    return t, v


def draw(mesh, ident, since, out=None):
    packets = [r for r in mesh.packets if r['from'] == ident]
    series = []
    for title, unit, source, key, fmt in PANELS:
        pts = [(r['_when'], r['decoded']['telemetry'][source][key]) for r in packets
               if key in r.get('decoded', {}).get('telemetry', {}).get(source, {})]
        if key == 'uptime_seconds':
            pts = [(t, v / 86400) for t, v in pts]
        if pts:
            series.append((title, unit, fmt, pts, None))
    for title, unit, key, fmt in (('Signal-to-noise ratio here', 'dB', 'rx_snr', '{:+.2f} dB'), ('Signal strength here', 'dBm', 'rx_rssi', '{:.0f} dBm')):
        pts = [(r['_when'], r[key]) for r in packets if key in r]
        relayed = [('relay_node' in r and r['relay_node'] != int(ident[-2:], 16)) for r in packets if key in r]
        if pts:
            series.append((title, unit, fmt, pts, relayed))
    if not series:
        return f'nothing to draw: no readings from {mesh.label(ident)} since {since:%Y-%m-%d %H:%M}'

    plt.rcParams.update({'font.size': 9, 'text.color': TEXT, 'axes.labelcolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED,
                         'axes.edgecolor': GRID, 'figure.facecolor': SURFACE, 'axes.facecolor': SURFACE})
    fig, axes = plt.subplots(len(series), 1, sharex=True, figsize=(9, 1.5 * len(series) + 0.9), squeeze=False)
    end = store.now()
    for ax, (title, unit, fmt, pts, relayed) in zip(axes[:, 0], series):
        times, values = [p[0] for p in pts], [p[1] for p in pts]
        if relayed is None:
            ax.plot(*broken(times, values), color=BLUE, lw=2, solid_capstyle='round', solid_joinstyle='round', zorder=2)
            ax.scatter(times, values, s=18 if len(times) > 80 else 36, color=BLUE, edgecolors=SURFACE, linewidths=1 if len(times) > 80 else 2, zorder=3)
        else:
            for flag, colour, marker, name in ((False, BLUE, 'o', 'direct'), (True, ORANGE, 's', 'relayed copy')):
                sel = [i for i, f in enumerate(relayed) if f == flag]
                if sel:
                    ax.scatter([times[i] for i in sel], [values[i] for i in sel], s=40, color=colour, marker=marker,
                               edgecolors=SURFACE, linewidths=2, zorder=3, label=name)
            if any(relayed):
                ax.legend(loc='upper left', frameon=False, ncols=2, labelcolor=TEXT, handletextpad=0.2, borderaxespad=0.2)
        ax.annotate(fmt.format(values[-1]), (times[-1], values[-1]), xytext=(8, 0), textcoords='offset points', va='center', color=TEXT)
        ax.set_title(f'{title} ({unit})', loc='left', fontsize=9, color=TEXT, pad=4)
        ax.grid(axis='y', color=GRID, lw=0.8)
        ax.set_axisbelow(True)
        ax.margins(y=0.25)
        ax.tick_params(length=0)
        ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(4))
        for side in ('top', 'right', 'left'):
            ax.spines[side].set_visible(False)
    last = axes[-1, 0]
    last.set_xlim(since, end + (end - since) * 0.09)   # room for the end labels
    locator = mdates.AutoDateLocator(minticks=4, maxticks=9)
    last.xaxis.set_major_locator(locator)
    last.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator, tz=end.tzinfo))
    user = mesh.nodes.get(ident, {}).get('user', {})
    fig.suptitle(f"{user.get('long_name', ident)} ({ident}), {since:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M}",
                 x=0.01, ha='left', fontsize=11, color=TEXT)
    fig.tight_layout(rect=(0, 0, 1, 0.985))
    path = out or store.DATA / 'plots' / f'{mesh.label(ident)}-{end:%Y%m%d-%H%M%S}.png'
    store.pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    return f'{len(series)} panels, {len(packets)} packets -> {path}'
