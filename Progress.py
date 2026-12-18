## Progress of an nmap scan: estimation and rendering.
##
## nmap reports its progress per phase (Ping Scan, Connect Scan, Service scan, NSE...),
## so its percentage and its "remaining" time start again from zero at every phase.
## ScanProgress turns these reports into one progress for the whole scan, using an
## estimated share (weight) of the scan for every phase, and it moves the bar smoothly
## between two reports (nmap may report only every few seconds).
##
## render() turns the state of a scan into colored text segments: (text, style name).
## Ui.py (curses) and the --informer mode (ANSI escapes) map the style names to colors.

import math
import re
import time

#### The phases of each kind of scan, in the order nmap runs them, with the share
#### of the total time that each one usually takes. Phases that finish in less than
#### the --stats-every interval are never reported, which is fine: a report of a
#### later phase means that every earlier phase is done.
PHASES = {
    'discovery': [('ping',0.85),('dns',0.15)],
    'hostup':    [('ping',0.85),('dns',0.15)],
    'ports':     [('ping',0.04),('dns',0.03),('portscan',0.93)],
    'version':   [('ping',0.02),('dns',0.02),('portscan',0.26),('service',0.60),('nse',0.10)],
    'os':        [('dns',0.02),('portscan',0.53),('os',0.45)],
    'udp':       [('dns',0.02),('portscan',0.98)],
}

#### Between two reports the bar moves on its own, but never further than this share
#### of what is left of the current phase, until nmap reports that it really got further.
#### nmap can report the same percentage for a long time (e.g. while it waits for
#### timeouts), so the bar must not run ahead of it.
INTERPOLATION_ROOM = 0.5
#### How fast the shown time left follows the newest estimate (0..1 per update)
ETA_SMOOTHING = 0.15
#### No time left is shown before this much of the scan is done / this many seconds passed
ETA_MIN_FRACTION = 0.03
ETA_MIN_ELAPSED = 1.5


def PhaseKey(task):
    task = (task or '').lower()
    if 'ping' in task:
        return 'ping'
    if 'dns' in task or 'resolution' in task:
        return 'dns'
    if 'service' in task:
        return 'service'
    if 'nse' in task or 'script' in task:
        return 'nse'
    if task.startswith('os') or 'os detection' in task:
        return 'os'
    if 'scan' in task:
        return 'portscan'
    return None


class ScanProgress:
    def __init__(self,label,kind,context=None,clock=time.monotonic):
        self.label = label
        self.context = context
        self.phases = PHASES.get(kind,[])
        self.clock = clock
        self.start = clock()

        self.phase = None          #### name of the current phase, as nmap calls it
        self.reported = 0.0        #### progress of the whole scan, at the last report
        self.report_time = None
        self.phase_end = None      #### progress of the whole scan when the current phase ends
        self.rate = None           #### expected progress per second in the current phase

        self.shown = 0.0           #### the bar never goes back
        self.eta = None            #### smoothed time left, in seconds
        self.ticks = 0

    def PhaseBounds(self,task):
        key = PhaseKey(task)
        start = 0.0
        for name, weight in self.phases:
            if name == key:
                return start, weight
            start += weight
        return None

    #### Called with every <taskprogress> report of nmap
    def Report(self,task,percent,remaining):
        now = self.clock()
        if task:
            self.phase = task
        bounds = self.PhaseBounds(task)
        if bounds is None or percent is None:
            return
        start, weight = bounds
        phase_fraction = max(0.0,min(1.0,percent/100.0))
        overall = max(self.reported,start + weight*phase_fraction)

        #### expected speed: the average speed of the scan so far. nmap's own time left
        #### for the phase is often far too low, so it is used only when it is slower.
        elapsed = now - self.start
        self.rate = overall/elapsed if elapsed > 0 and overall > 0 else None
        if self.rate and remaining and phase_fraction < 1:
            self.rate = min(self.rate,weight*(1-phase_fraction)/remaining)

        self.reported = overall
        self.report_time = now
        self.phase_end = max(start + weight,overall)

    #### Progress of the whole scan right now (0..1), moved forward between reports
    def Fraction(self,now):
        fraction = self.reported
        if self.report_time is not None and self.rate and self.phase_end is not None:
            room = (self.phase_end - self.reported)*INTERPOLATION_ROOM
            if room > 0:
                passed = now - self.report_time
                #### starts at the expected speed and slows down as it gets close to
                #### the end of the phase, so that it does not run ahead of nmap
                fraction += room*(1-math.exp(-self.rate*passed/room))
        self.shown = max(self.shown,min(fraction,0.999))
        return self.shown

    #### The state that is drawn: called every time the progress is shown
    def Snapshot(self):
        now = self.clock()
        elapsed = now - self.start
        fraction = self.Fraction(now)

        #### time left at the average speed so far. Because the bar slows down when nmap
        #### stops reporting, this grows when the scan stalls instead of reaching zero.
        if fraction >= ETA_MIN_FRACTION and elapsed >= ETA_MIN_ELAPSED:
            estimate = elapsed*(1-fraction)/fraction
            if self.eta is None:
                self.eta = estimate
            else:
                self.eta += (estimate - self.eta)*ETA_SMOOTHING

        self.ticks += 1
        return {
            'label': self.label,
            'context': self.context,
            'phase': self.phase,
            'fraction': fraction,
            'elapsed': elapsed,
            'eta': self.eta,
            'tick': self.ticks,
        }


########## Rendering ##########

SPINNER = '◐◓◑◒'
PARTIAL_BLOCKS = ' ▏▎▍▌▋▊▉'
#### number of different colors in the gradient of the bar (styles bar0 .. bar9)
BAR_GRADIENT_STEPS = 10
BAR_MIN = 10
BAR_MAX = 32


def FormatDuration(seconds):
    seconds = int(round(seconds))
    hours, seconds = divmod(seconds,3600)
    minutes, seconds = divmod(seconds,60)
    if hours:
        return '%d:%02d:%02d' % (hours,minutes,seconds)
    return '%02d:%02d' % (minutes,seconds)


def RenderBar(fraction,width):
    segments = [('▕','bar_edge')]
    exact = fraction*width
    full = int(exact)
    partial = int((exact - full)*len(PARTIAL_BLOCKS))
    for cell in range(width):
        style = 'bar'+str(int(cell*BAR_GRADIENT_STEPS/width))
        if cell < full:
            segments.append(('█',style))
        elif cell == full and partial > 0:
            segments.append((PARTIAL_BLOCKS[partial],style))
        else:
            segments.append(('░','bar_empty'))
    segments.append(('▏','bar_edge'))
    return segments


#### Returns a list of (text, style) that fits in width columns.
#### The less important parts are left out first when there is no room.
def Render(state,width,with_label=False):
    spinner = [(SPINNER[state['tick'] % len(SPINNER)],'spin'),(' ','sep')]
    percent = [(' %5.1f%%' % (state['fraction']*100),'pct')]

    if state['eta'] is None:
        eta = [('ETA ','eta_label'),('calc…','eta_wait')]
    else:
        eta = [('ETA ','eta_label'),(FormatDuration(state['eta']),'eta')]
    eta = [(' // ','sep')] + eta
    phase = []
    if state['phase']:
        #### e.g. 'Parallel DNS resolution of 12 hosts.' -> 'PARALLEL DNS RESOLUTION'
        name = re.sub(r'\s+of\s+\d+\s+hosts?\.?$','',state['phase']).strip(' .')
        phase = [(' // ','sep'),(name.upper(),'phase')]
    elapsed = [(' // ','sep'),('T+','time_label'),(FormatDuration(state['elapsed']),'time')]

    label = []
    if with_label:
        text = state['label']
        if state['context']:
            label.append((state['context']+' ','ctx'))
        label += [(text,'label'),(' ','sep')]

    def length(parts):
        return sum(len(text) for text, style in parts)

    #### The width of the bar depends only on the room there is, so that it does not change
    #### while the text after it changes: the time left is always kept next to it, the
    #### phase and the elapsed time are shown only when they fit.
    eta_room = max(len(' // ETA 00:00'),length(eta))
    bar_width = min(BAR_MAX,width - length(label + spinner + percent) - eta_room - 2)
    if bar_width < BAR_MIN:
        bar_width = min(BAR_MAX,width - length(label + spinner + percent) - 2)
        eta = []
    if bar_width < BAR_MIN:
        #### not even the bar fits; show what does
        segments = label + spinner + percent
    else:
        segments = label + spinner + RenderBar(state['fraction'],bar_width) + percent + eta
        for part in [phase,elapsed]:
            if length(segments) + length(part) <= width:
                segments += part

    #### cut what is left over (very narrow screens)
    result = []
    used = 0
    for text, style in segments:
        if used + len(text) > width:
            text = text[:max(0,width - used)]
        if text:
            result.append((text,style))
        used += len(text)
    return result


########## Colors ##########

#### Dark cyberpunk palette, as xterm 256 color numbers: neon magenta to cyan
BAR_GRADIENT_256 = [201,200,199,163,129,93,63,33,39,51]
STYLES_256 = {
    'spin': (201,True),
    'bar_edge': (93,False),
    'bar_empty': (54,False),
    'pct': (226,True),
    'sep': (93,False),
    'phase': (51,True),
    'time_label': (244,False),
    'time': (250,False),
    'eta_label': (244,False),
    'eta': (46,True),
    'eta_wait': (208,False),
    'label': (51,True),
    'ctx': (213,True),
}
for index, color in enumerate(BAR_GRADIENT_256):
    STYLES_256['bar'+str(index)] = (color,False)

#### The same with the 8 basic colors (curses color numbers), for terminals without 256 colors
BLACK, RED, GREEN, YELLOW, BLUE, MAGENTA, CYAN, WHITE = range(8)
STYLES_8 = {
    'spin': (MAGENTA,True),
    'bar_edge': (MAGENTA,False),
    'bar_empty': (BLUE,False),
    'pct': (YELLOW,True),
    'sep': (MAGENTA,False),
    'phase': (CYAN,True),
    'time_label': (WHITE,False),
    'time': (WHITE,False),
    'eta_label': (WHITE,False),
    'eta': (GREEN,True),
    'eta_wait': (YELLOW,False),
    'label': (CYAN,True),
    'ctx': (MAGENTA,True),
}
for index in range(BAR_GRADIENT_STEPS):
    STYLES_8['bar'+str(index)] = (MAGENTA if index < BAR_GRADIENT_STEPS/2 else CYAN,False)


#### ANSI escapes for the --informer mode (no curses)
def RenderAnsi(segments):
    out = ''
    for text, style in segments:
        color, bold = STYLES_256.get(style,(250,False))
        out += '\x1b[0;' + ('1;' if bold else '') + '38;5;' + str(color) + 'm' + text
    return out + '\x1b[0m'
