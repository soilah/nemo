## The screens of NeMo, built with the framework of Ui.py.
##
## Dashboards (network overview, port monitor, host monitors) run their scans in a worker
## thread that only updates the data of the view; the view draws it on every refresh.

import curses
import ipaddress
import threading
import time

import Engine
import LocalNetworks
import Progress
from Ui import (CONTINUE, KEY_ENTER, KEY_ESC, KEY_UP, KEY_DOWN, View, Column, TableView,
                LineEdit, Wrap, FormatDuration, FormatClock, MeterSegments, DrawKeyValues,
                DrawProgressLine, StopThread, SessionInfo)

LOCALHOST_MAC = '____LOCALHOST____'

EVENT_BADGES = {
    Engine.EVENT_UP: ('UP','badge_ok'),
    Engine.EVENT_DOWN: ('DOWN','badge_bad'),
    Engine.EVENT_OPEN: ('OPEN','badge_new'),
    Engine.EVENT_CLOSE: ('CLOSED','badge_warn'),
    Engine.EVENT_INFO: ('INFO','badge_dim'),
    Engine.EVENT_ERROR: ('ERROR','badge_bad'),
}


########## Helpers about hosts ##########

_local_ips = None

#### The addresses of this machine (to mark it in the lists)
def LocalIps():
    global _local_ips
    if _local_ips is None:
        _local_ips = set(choice.value.split('/')[0] for choice in LocalNetworks.InterfaceNetworks())
    return _local_ips


def HostLabel(ip,hostname):
    return ip + (' (' + hostname + ')' if hostname else '')


#### MAC address and vendor, as (text, style). nmap only finds them when running as root
#### and for hosts of the local network.
def HostMac(host):
    if not host.mac or host.mac == LOCALHOST_MAC:
        return ('this machine','cyan_dim') if host.ip in LocalIps() else ('no mac (needs root)' if not Engine.IsRoot() else 'no mac','muted')
    return (host.mac,'text')


def HostVendor(host):
    vendor = host.mac_type if host.mac_type and host.mac_type != 'Unknown' else ''
    return (vendor,'dim') if vendor else ('unknown vendor','muted')


#### The open tcp ports saved by the last port scan of the host
def KnownPorts(host):
    ports = host.json_tcp_ports if host.json_tcp_ports is not None else host.ports_tcp
    return [p.num for p in ports] if ports is not None else None


def PortsSummary(ports,width):
    if ports is None:
        return ('not scanned yet','muted')
    if not ports:
        return ('no open ports','muted')
    text = ' '.join(ports)
    if len(text) > width:
        text = text[:width-1] + '…'
    return (text,'amber')


########## Building blocks of the dashboards ##########

#### A row of small boxes with a label and a value: [(label, value, style)] or
#### [(label, value, style, fraction)] to also show a meter after the value
def DrawTiles(canvas,y,x,w,tiles):
    count = len(tiles)
    tile_w = (w - (count - 1))//count
    for index, tile in enumerate(tiles):
        label, value, style = tile[:3]
        tile_x = x + index*(tile_w + 1)
        canvas.Box(y,tile_x,3,tile_w,label,title_style='muted')
        end = tile_x + 2 + canvas.Put(y+1,tile_x+2,str(value),style,tile_w-4)
        if len(tile) > 3 and tile[3] is not None:
            meter_w = tile_x + tile_w - 2 - (end + 2)
            if meter_w >= 4:
                canvas.Segments(y+1,end+2,MeterSegments(tile[3],meter_w))


#### One line about what the worker is doing: a scan with its progress, or the time
#### until the next scan.
def DrawStatusStrip(canvas,y,x,w,nemo,phase,label,next_at=None,period=None,right=''):
    if right:
        canvas.Put(y,x+w-len(right),right,'muted')
        w -= len(right) + 2
    if phase == 'scanning':
        end = canvas.Segments(y,x,[(' ◉ ','magenta'),(label.upper()+'  ','cyan')],w)
        DrawProgressLine(canvas,y,end,x+w-end,nemo,waiting='starting nmap…')
    elif phase == 'waiting' and next_at is not None:
        remaining = max(0,next_at - time.time())
        end = canvas.Segments(y,x,[(' ◷ ','purple'),('NEXT SCAN IN ','dim'),(FormatDuration(remaining)+'  ','bright')],w)
        gauge = min(30,x + w - end - 2)
        if gauge > 5 and period:
            canvas.Segments(y,end,MeterSegments(1 - remaining/max(1,period),gauge))
    elif phase == 'stopped':
        canvas.Segments(y,x,[(' ■ ','muted'),('STOPPED','muted')],w)
    else:
        canvas.Segments(y,x,[(' ◌ ','muted'),(label.upper() or 'STARTING','dim')],w)


def DrawEvents(canvas,y,x,h,w,log,title='EVENTS'):
    canvas.Box(y,x,h,w,title,right=str(len(log))+' total')
    events = log.Latest(h-2)
    if not events:
        canvas.Put(y+1,x+2,'no events yet','muted')
        return
    for row, event in enumerate(reversed(events)):
        label, style = EVENT_BADGES.get(event.kind,('INFO','badge_dim'))
        canvas.Segments(y+1+row,x+2,[(FormatClock(event.time)+' ','muted'),(' '+label.ljust(6)+' ',style),(' '+event.text,'text')],w-4)


class Card:
    def __init__(self,title,lines,badge=None,badge_style='badge_dim',border=None,title_style=None,progress=False):
        self.title = title
        self.lines = lines          #### [[(text, style)]]
        self.badge = badge
        self.badge_style = badge_style
        self.border = border
        self.title_style = title_style
        self.progress = progress    #### draw the progress of the running scan as the last line

    def Height(self):
        return len(self.lines) + 2 + (1 if self.progress else 0)


#### Draws cards in a grid that fills the width, row by row (so that they keep their order),
#### scrolled by scroll rows. The cards of a row have the same height.
#### card_w is the smallest width of a card. Returns the total height of the grid.
def DrawCards(canvas,y,x,h,w,cards,card_w,scroll,nemo):
    columns = max(1,(w + 1)//(card_w + 1))
    card_w = (w - (columns - 1))//columns
    places = []
    top = 0
    for first in range(0,len(cards),columns):
        row = cards[first:first+columns]
        row_h = max(card.Height() for card in row)
        for column, card in enumerate(row):
            places.append((column,top,row_h,card))
        top += row_h
    total = top

    canvas.clip = (y,y+h)
    try:
        for column, top, card_h, card in places:
            card_y = y + top - scroll
            if card_y + card_h <= y or card_y >= y + h:
                continue
            card_x = x + column*(card_w + 1)
            canvas.Box(card_y,card_x,card_h,card_w,card.title,style=card.border,title_style=card.title_style)
            if card.badge:
                canvas.Badge(card_y,card_x+card_w-len(card.badge)-4,card.badge,card.badge_style)
            for row, line in enumerate(card.lines):
                canvas.Segments(card_y+1+row,card_x+2,line,card_w-4)
            if card.progress:
                DrawProgressLine(canvas,card_y+1+len(card.lines),card_x+2,card_w-4,nemo,waiting='scanning…')
    finally:
        canvas.clip = None

    if total > h:
        thumb = max(1,h*h//total)
        pos = (h - thumb)*min(scroll,total-h)//max(1,total - h)
        for row in range(h):
            inside = pos <= row < pos + thumb
            canvas.Put(y+row,x+w,'┃' if inside else '│','magenta' if inside else 'faint')
    return total


#### A dashboard: a view with a worker thread that scans until the view is closed
class Dashboard(View):
    def __init__(self,nemo):
        self.nemo = nemo
        self.thread = None
        self.lock = threading.Lock()
        self.events = Engine.EventLog()
        self.wake = False           #### set by 'r': scan now instead of waiting
        self.phase = 'starting'
        self.label = ''
        self.next_at = None
        self.scroll = 0
        self.content_height = 0
        self.page = 10
        self.show_events = True

    def Worker(self):
        pass

    def RunWorker(self):
        try:
            self.Worker()
        except Exception as error:
            self.events.Add(Engine.EVENT_ERROR,str(error))
            self.phase = 'stopped'

    def Tick(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.RunWorker,daemon=True)
            self.thread.start()
        return CONTINUE

    def Scanning(self,label):
        self.phase = 'scanning'
        self.label = label

    #### Waits for the next scan. Returns False if the view was closed.
    def WaitNextScan(self):
        period = int(self.nemo.scan_period)
        self.phase = 'waiting'
        self.next_at = time.time() + period
        self.wake = False
        result = Engine.Wait(period,self.nemo.network_status.stopped,lambda: self.wake)
        self.next_at = None
        return result

    def Stopped(self):
        return self.nemo.network_status.stopped.is_set()

    def Keys(self):
        keys = [('↑↓','scroll'),('R','scan now')]
        keys.append(('E','hide events' if self.show_events else 'show events'))
        return keys + [('Q','back')]

    def OnKey(self,key):
        if key in (ord('q'),ord('Q'),KEY_ESC):
            StopThread(self.nemo,self.thread)
            return None
        if key in (ord('r'),ord('R')):
            self.wake = True
        elif key in (ord('e'),ord('E')):
            self.show_events = not self.show_events
        elif key in KEY_UP:
            self.scroll = max(0,self.scroll - 1)
        elif key in KEY_DOWN:
            self.scroll += 1
        elif key == curses.KEY_PPAGE:
            self.scroll = max(0,self.scroll - self.page)
        elif key in (curses.KEY_NPAGE,ord(' ')):
            self.scroll += self.page
        elif key == curses.KEY_HOME:
            self.scroll = 0
        elif key == curses.KEY_END:
            self.scroll = 1 << 30
        return CONTINUE

    #### Splits the body in the area of the cards and the events panel
    def Areas(self,y,h):
        events_h = 0
        if self.show_events:
            events_h = 7 if h >= 28 else (5 if h >= 12 else 0)
        return h - events_h, events_h

    def ClampScroll(self,visible):
        self.page = max(1,visible - 2)
        self.scroll = max(0,min(self.scroll,max(0,self.content_height - visible)))


########## Simple network scan ##########

class NetworkView(Dashboard):
    def __init__(self,nemo):
        Dashboard.__init__(self,nemo)
        self.hosts = []
        self.gone = []
        self.new_ips = set()
        self.scans = 0
        self.last_scan = None
        self.last_duration = None

    def Title(self):
        return 'Network Scan'

    def Status(self):
        return 'scan every ' + str(self.nemo.scan_period) + 's'

    def Worker(self):
        nemo = self.nemo
        baseline = not nemo.network_status.hosts
        while not self.Stopped():
            self.Scanning('searching for hosts')
            started = time.time()
            hosts, new_hosts, gone = Engine.Discover(nemo)
            if self.Stopped():
                break
            if baseline:
                self.events.Add(Engine.EVENT_INFO,'first scan: ' + str(len(hosts)) + ' hosts on ' + str(nemo.network))
                new_hosts = []
            for host in new_hosts:
                self.events.Add(Engine.EVENT_UP,HostLabel(host.ip,host.hostname) + ' joined the network')
                if nemo.send_mail:
                    host.NotifyUp()
            for host in gone:
                self.events.Add(Engine.EVENT_DOWN,HostLabel(host.ip,host.hostname) + ' left the network')
                if nemo.send_mail:
                    host.NotifyDown()
            with self.lock:
                self.hosts = hosts
                self.gone = gone
                self.new_ips = set(h.ip for h in new_hosts)
                self.scans += 1
                self.last_scan = time.time()
                self.last_duration = self.last_scan - started
            baseline = False
            if not self.WaitNextScan():
                break
        self.phase = 'stopped'

    def MakeCards(self,card_w):
        with self.lock:
            hosts, gone, new_ips = list(self.hosts), list(self.gone), set(self.new_ips)
        cards = []
        for host in hosts + gone:
            is_gone = host in gone
            badge, badge_style, border = None, 'badge_dim', None
            if is_gone:
                badge, badge_style, border = 'GONE', 'badge_bad', 'red_dim'
            elif host.ip in new_ips:
                badge, badge_style, border = 'NEW', 'badge_new', 'border_focus'
            elif host.ip in LocalIps():
                badge, badge_style = 'THIS HOST', 'badge_info'
            lines = [
                [(host.hostname or 'no hostname','cyan' if host.hostname else 'muted')],
                [HostMac(host)],
                [HostVendor(host)],
                [('ports ','muted'),PortsSummary(KnownPorts(host),card_w-10)],
            ]
            cards.append(Card(host.ip,lines,badge,badge_style,border,'muted' if is_gone else 'bright'))
        return cards

    def Draw(self,canvas,y,x,h,w):
        nemo = self.nemo
        with self.lock:
            tiles = [
                ('HOSTS',len(self.hosts),'cyan'),
                ('NEW',len(self.new_ips),'magenta' if self.new_ips else 'muted'),
                ('GONE',len(self.gone),'red' if self.gone else 'muted'),
                ('SCANS',self.scans,'text'),
                ('LAST SCAN',FormatClock(self.last_scan) + '  (' + FormatDuration(self.last_duration) + ')' if self.last_scan else '-','text'),
            ]
        DrawTiles(canvas,y,x+1,w-2,tiles)
        right = 'network ' + str(nemo.network)
        DrawStatusStrip(canvas,y+3,x+1,w-2,nemo,self.phase,self.label,self.next_at,nemo.scan_period,right)

        grid_y = y + 5
        grid_h, events_h = self.Areas(grid_y,h - 5)
        cards = self.MakeCards(30)
        if not cards:
            message = 'searching for hosts…' if self.scans == 0 else 'no hosts found'
            canvas.Put(grid_y+1,x+3,message,'muted')
        self.ClampScroll(grid_h)
        self.content_height = DrawCards(canvas,grid_y,x+1,grid_h,w-3,cards,30,self.scroll,nemo)
        if events_h:
            DrawEvents(canvas,y+h-events_h,x+1,events_h,w-2,self.events)


########## Network port scan ##########

class PortsView(Dashboard):
    def __init__(self,nemo):
        Dashboard.__init__(self,nemo)
        self.order = []             #### hosts of the current cycle
        self.states = dict()        #### ip -> queued / checking / scanning / done / down
        self.results = dict()       #### ip -> Engine.PortResult of the last scan
        self.current = None
        self.cycle = 0
        self.changes = 0

    def Title(self):
        return 'Port Scan'

    def Status(self):
        nemo = self.nemo
        return ('version scan' if nemo.scan_type == 2 else 'port scan') + ' · every ' + str(nemo.scan_period) + 's'

    def Worker(self):
        nemo = self.nemo
        scanner = nemo.network_scanner
        while not self.Stopped():
            self.Scanning('searching for hosts')
            hosts, new_hosts, gone = Engine.Discover(nemo)
            if self.Stopped():
                break
            self.cycle += 1
            with self.lock:
                self.order = list(hosts)
                self.states = dict((h.ip,'queued') for h in hosts)
            for index, host in enumerate(hosts):
                if self.Stopped():
                    break
                context = '[host ' + str(index+1) + '/' + str(len(hosts)) + ']'
                scanner.SetProgressContext(context)
                self.current = host.ip
                self.Scanning('scanning ' + host.ip + ' ' + context)
                self.states[host.ip] = 'checking'
                try:
                    if not scanner.IsHostUp(host.ip,progress=False):
                        if self.Stopped():
                            break
                        self.states[host.ip] = 'down'
                        continue
                    self.states[host.ip] = 'scanning'
                    result = Engine.ScanPorts(nemo,host.ip)
                finally:
                    scanner.SetProgressContext(None)
                if self.Stopped():
                    break
                with self.lock:
                    self.results[host.ip] = result
                    self.states[host.ip] = 'error' if result.error else 'done'
                for port in result.opened:
                    self.events.Add(Engine.EVENT_OPEN,host.ip + '  ' + port.num + '/' + result.protocol + ' ' + (port.service or ''))
                for port in result.closed:
                    self.events.Add(Engine.EVENT_CLOSE,host.ip + '  ' + port.num + '/' + result.protocol + ' ' + (port.service or ''))
                self.changes += len(result.opened) + len(result.closed)
            self.current = None
            if self.Stopped():
                break
            self.events.Add(Engine.EVENT_INFO,'cycle ' + str(self.cycle) + ' done: ' + str(len(hosts)) + ' hosts')
            if not self.WaitNextScan():
                break
        self.phase = 'stopped'

    def PortLines(self,result,width):
        lines = []
        version_scan = result.version_scan
        opened = set(p.num for p in result.opened)
        service_w = 12
        for port in result.ports:
            new = port.num in opened
            line = [('+ ' if new else '  ','green' if new else 'muted'),
                    ((port.num+'/'+result.protocol).ljust(10),'green' if new else 'amber'),
                    ((port.service or '?').ljust(service_w),'cyan')]
            if version_scan and port.version:
                line.append((port.version.strip(' -'),'dim'))
            lines.append(line)
        for port in result.closed:
            lines.append([('− ','red'),((port.num+'/'+result.protocol).ljust(10),'red_dim'),((port.service or '?').ljust(service_w),'red_dim'),('closed','red_dim')])
        if not result.ports and not result.closed:
            lines.append([('no open ports','muted')])
        return lines

    def MakeCards(self,card_w):
        with self.lock:
            order, states, results = list(self.order), dict(self.states), dict(self.results)
        cards = []
        for host in order:
            state = states.get(host.ip,'queued')
            result = results.get(host.ip)
            lines = [[(host.hostname or 'no hostname','cyan' if host.hostname else 'muted')]]
            badge, badge_style, border = state.upper(), 'badge_dim', None
            progress = False
            if state in ('checking','scanning'):
                badge, badge_style, border = 'SCANNING', 'badge_info', 'border_focus'
                progress = state == 'scanning'
            elif state == 'down':
                badge, badge_style, border = 'DOWN', 'badge_bad', 'red_dim'
            elif state == 'error':
                badge, badge_style = 'ERROR', 'badge_bad'
            if result is not None and result.ports is not None:
                lines += self.PortLines(result,card_w)
                summary = str(len(result.ports)) + ' open · ' + FormatClock(result.time)
                if state == 'done':
                    if result.Changed():
                        badge, badge_style, border = 'CHANGED', 'badge_new', 'border_focus'
                    else:
                        badge, badge_style = ('FIRST SCAN' if result.baseline else 'OK'), ('badge_info' if result.baseline else 'badge_ok')
                elif state == 'queued':
                    summary += ' · previous cycle'
                lines.append([(summary,'muted')])
            elif result is not None and result.error:
                lines.append([(result.error,'red_dim')])
            elif state == 'queued':
                lines.append([('waiting for its turn','muted')])
            cards.append(Card(HostLabel(host.ip,''),lines,badge,badge_style,border,'bright',progress))
        return cards

    def Draw(self,canvas,y,x,h,w):
        nemo = self.nemo
        with self.lock:
            done = sum(1 for state in self.states.values() if state in ('done','down','error'))
            open_ports = sum(len(r.ports) for r in self.results.values() if r.ports is not None)
            up = sum(1 for state in self.states.values() if state != 'down')
            tiles = [
                ('HOSTS',str(up) + ' up / ' + str(len(self.order)),'cyan'),
                ('PROGRESS',str(done) + '/' + str(len(self.order)),'text',done/max(1,len(self.order))),
                ('OPEN PORTS',open_ports,'amber'),
                ('CHANGES',self.changes,'magenta' if self.changes else 'muted'),
                ('CYCLE',self.cycle,'text'),
            ]
        DrawTiles(canvas,y,x+1,w-2,tiles)
        DrawStatusStrip(canvas,y+3,x+1,w-2,nemo,self.phase,self.label,self.next_at,nemo.scan_period,'network '+str(nemo.network))
        grid_y = y + 5
        grid_h, events_h = self.Areas(grid_y,h - 5)
        card_w = 58 if nemo.scan_type == 2 else 40
        cards = self.MakeCards(card_w)
        if not cards:
            canvas.Put(grid_y+1,x+3,'searching for hosts…' if self.cycle == 0 else 'no hosts found','muted')
        self.ClampScroll(grid_h)
        self.content_height = DrawCards(canvas,grid_y,x+1,grid_h,w-3,cards,card_w,self.scroll,nemo)
        if events_h:
            DrawEvents(canvas,y+h-events_h,x+1,events_h,w-2,self.events,'PORT CHANGES')


########## Host monitors ##########

class HostStatusView(Dashboard):
    HISTORY = 400

    def __init__(self,nemo,host):
        Dashboard.__init__(self,nemo)
        self.host = host
        self.up = None
        self.since = None
        self.checks = 0
        self.ups = 0
        self.last_check = None
        self.history = []           #### True / False of the last checks

    def Title(self):
        return 'Status ' + self.host.ip

    def Keys(self):
        return [('Q','back')]

    def Status(self):
        return 'checked every second'

    def Worker(self):
        scanner = self.nemo.network_scanner
        first = True
        while not self.Stopped():
            if first:
                self.Scanning('checking ' + self.host.ip)
            up = scanner.IsHostUp(self.host.ip,progress=first)
            if self.Stopped():
                break
            self.phase = 'watching'
            now = time.time()
            with self.lock:
                if up != self.up:
                    if self.up is not None or not first:
                        self.events.Add(Engine.EVENT_UP if up else Engine.EVENT_DOWN,HostLabel(self.host.ip,self.host.hostname) + (' is up' if up else ' is down'))
                    else:
                        self.events.Add(Engine.EVENT_INFO,'monitoring started: host is ' + ('up' if up else 'down'))
                    self.up = up
                    self.since = now
                self.checks += 1
                self.ups += 1 if up else 0
                self.last_check = now
                self.history.append(up)
                del self.history[:-self.HISTORY]
            first = False
            if not Engine.Wait(1,self.nemo.network_status.stopped):
                break
        self.phase = 'stopped'

    def Draw(self,canvas,y,x,h,w):
        host = self.host
        with self.lock:
            up, since, checks, ups, last, history = self.up, self.since, self.checks, self.ups, self.last_check, list(self.history)

        left_w = min(46,w//2 - 2)
        #### the events get 8 rows, the status and the heartbeat the rest
        top_h = max(14,h - 8)
        #### status block
        canvas.Box(y,x+1,top_h,left_w,'STATUS',focus=True)
        if up is None:
            DrawProgressLine(canvas,y+3,x+4,left_w-6,self.nemo,waiting='first check…')
        else:
            style = 'badge_ok' if up else 'badge_bad'
            text = '● ONLINE' if up else '○ OFFLINE'
            canvas.Fill(y+2,x+4,3,left_w-6,style)
            canvas.Put(y+3,x+4+(left_w-6-len(text))//2,text,style)
            pairs = [
                ('since',FormatClock(since) + '  (' + FormatDuration(time.time()-since) + ')','text'),
                ('last check',FormatClock(last),'text'),
                ('checks',str(checks),'text'),
            ]
            row = DrawKeyValues(canvas,y+6,x+4,left_w-6,pairs,12)
            ratio = ups/max(1,checks)
            canvas.Put(row+1,x+4,'AVAILABILITY','muted')
            canvas.Put(row+1,x+4+14,'%.1f%%' % (ratio*100),'green' if ratio > 0.99 else 'amber')
            canvas.Segments(row+2,x+4,MeterSegments(ratio,left_w-8))

        #### host details and heartbeat
        right_x = x + left_w + 2
        right_w = w - left_w - 3
        canvas.Box(y,right_x,top_h,right_w,'HOST')
        pairs = [
            ('address',host.ip,'cyan'),
            ('hostname',host.hostname or '-','text'),
            ('mac',HostMac(host)[0],HostMac(host)[1]),
            ('vendor',HostVendor(host)[0],HostVendor(host)[1]),
            ('known ports',PortsSummary(KnownPorts(host),right_w-20)[0],PortsSummary(KnownPorts(host),right_w-20)[1]),
        ]
        DrawKeyValues(canvas,y+2,right_x+3,right_w-6,pairs)
        canvas.Put(y+8,right_x+3,'HEARTBEAT','muted')
        canvas.Put(y+8,right_x+13,'one mark per check, newest last','dim')
        #### the checks fill the rows from the top, like text; the newest is the last mark
        beat_w = right_w - 6
        beat_rows = max(1,top_h - 11)
        shown = history[-beat_w*beat_rows:]
        for row in range(beat_rows):
            line = shown[row*beat_w:(row+1)*beat_w]
            canvas.Segments(y+10+row,right_x+3,[('▇' if ok else '▁','green' if ok else 'red') for ok in line],beat_w)

        DrawEvents(canvas,y+top_h,x+1,h-top_h,w-2,self.events,'CHANGES')


class HostPortsView(Dashboard):
    def __init__(self,nemo,host):
        Dashboard.__init__(self,nemo)
        self.host = host
        self.result = None
        self.up = None
        self.scans = 0
        self.changes = 0

    def Title(self):
        return 'Ports ' + self.host.ip

    def Status(self):
        return 'scan every ' + str(self.nemo.scan_period) + 's'

    def Worker(self):
        nemo = self.nemo
        while not self.Stopped():
            self.Scanning('scanning ' + self.host.ip)
            self.up = nemo.network_scanner.IsHostUp(self.host.ip,progress=False)
            if self.Stopped():
                break
            if self.up:
                result = Engine.ScanPorts(nemo,self.host.ip)
                if self.Stopped():
                    break
                with self.lock:
                    self.result = result
                    self.scans += 1
                for port in result.opened:
                    self.events.Add(Engine.EVENT_OPEN,port.num + '/' + result.protocol + ' ' + (port.service or '') + ' opened')
                for port in result.closed:
                    self.events.Add(Engine.EVENT_CLOSE,port.num + '/' + result.protocol + ' ' + (port.service or '') + ' closed')
                self.changes += len(result.opened) + len(result.closed)
            else:
                self.events.Add(Engine.EVENT_DOWN,self.host.ip + ' is down')
            if not self.WaitNextScan():
                break
        self.phase = 'stopped'

    def Draw(self,canvas,y,x,h,w):
        nemo = self.nemo
        with self.lock:
            result = self.result
        tiles = [
            ('HOST',HostLabel(self.host.ip,self.host.hostname),'cyan'),
            ('STATE','-' if self.up is None else ('UP' if self.up else 'DOWN'),'muted' if self.up is None else ('green' if self.up else 'red')),
            ('OPEN PORTS',len(result.ports) if result and result.ports is not None else '-','amber'),
            ('CHANGES',self.changes,'magenta' if self.changes else 'muted'),
            ('SCANS',self.scans,'text'),
        ]
        DrawTiles(canvas,y,x+1,w-2,tiles)
        DrawStatusStrip(canvas,y+3,x+1,w-2,nemo,self.phase,self.label,self.next_at,nemo.scan_period)
        body_y = y + 5
        body_h = h - 5
        events_w = min(60,w//3) if w >= 110 else 0
        table_w = w - 2 - (events_w + 1 if events_w else 0)
        table_h = body_h if events_w else body_h - (8 if body_h > 16 else 0)
        rows = []
        if result is not None and result.ports is not None:
            rows = PortRows(result,result.version_scan)
        self.content_height = len(rows)
        self.ClampScroll(table_h - 3)
        DrawPortTable(canvas,body_y,x+1,table_h,table_w,rows,self.scroll,'OPEN PORTS',
                      'waiting for the first scan…' if result is None else 'no open ports')
        if events_w:
            DrawEvents(canvas,body_y,x+2+table_w,body_h,events_w,self.events,'CHANGES')
        elif body_h - table_h > 2:
            DrawEvents(canvas,body_y+table_h,x+1,body_h-table_h,w-2,self.events,'CHANGES')


#### Rows of a port table: [port, service, version, change]
def PortRows(result,with_version):
    opened = set(p.num for p in result.opened)
    rows = []
    for port in result.ports:
        new = port.num in opened
        rows.append([((port.num+'/'+result.protocol),'green' if new else 'amber'),(port.service or '?','cyan'),
                     ((port.version or '').strip(' -') if with_version else '','dim'),('NEW' if new else '','green')])
    for port in result.closed:
        rows.append([((port.num+'/'+result.protocol),'red_dim'),(port.service or '?','red_dim'),('','dim'),('CLOSED','red')])
    return rows


def DrawPortTable(canvas,y,x,h,w,rows,scroll,title,empty,focus=False):
    canvas.Box(y,x,h,w,title,focus=focus,right=str(len(rows))+' ports' if rows else None)
    inner_w = w - 4
    widths = [11,16,max(10,inner_w-11-16-8-6),8]
    names = ['PORT','SERVICE','VERSION','']
    col_x = x + 2
    for name, width in zip(names,widths):
        canvas.Put(y+1,col_x,name,'purple',width)
        col_x += width + 2
    canvas.HLine(y+2,x+2,inner_w,'faint')
    if not rows:
        canvas.Put(y+3,x+2,empty,'muted')
        return
    for row_number, row in enumerate(rows[scroll:scroll+max(0,h-4)]):
        col_x = x + 2
        for (text, style), width in zip(row,widths):
            canvas.Put(y+3+row_number,col_x,text,style,width)
            col_x += width + 2
    if len(rows) > h - 4:
        canvas.Put(y+h-1,x+w-12,' ↓ more ','magenta')


########## Analyzer results ##########

class AnalyzerResultView(View):
    def __init__(self,nemo,host,action_name,port_result=None,os_result=None,notice=None,duration=0):
        self.nemo = nemo
        self.host = host
        self.action_name = action_name
        self.port_result = port_result
        self.os_result = os_result
        self.notice = notice
        self.duration = duration
        self.finished = time.time()
        self.focus = 0
        self.scrolls = [0,0]

    def Title(self):
        return self.action_name

    def Panels(self):
        panels = []
        if self.os_result is not None:
            panels.append('os')
        if self.port_result is not None:
            panels.append('ports')
        return panels

    def Keys(self):
        keys = [('↑↓','scroll')]
        if len(self.Panels()) > 1:
            keys.append(('TAB','switch panel'))
        return keys + [('R','run again'),('Q','back')]

    def OnKey(self,key):
        panels = self.Panels()
        if key in (ord('q'),ord('Q'),KEY_ESC):
            return 'back'
        if key in (ord('r'),ord('R')):
            return 'again'
        if key in (9,ord('n'),ord('N')) and len(panels) > 1:
            self.focus = (self.focus + 1) % len(panels)
        elif key in KEY_UP:
            self.scrolls[self.focus] = max(0,self.scrolls[self.focus] - 1)
        elif key in KEY_DOWN:
            self.scrolls[self.focus] += 1
        return CONTINUE

    def OsLines(self):
        result = self.os_result
        if result.info is None:
            lines = [[('Could not determine the OS.','red')]]
            if not result.host_up:
                lines.append([('The host did not answer: it may be down or in another network.','dim')])
            if not Engine.IsRoot():
                lines.append([('OS detection needs root: run NeMo with sudo.','amber')])
            return lines
        info = result.info
        lines = []
        for name, value in [('MAC',info['mac']),('VENDOR',info['vendor']),('DEVICE',info['device']),('RUNNING',info['running'])]:
            lines.append([(name.ljust(10),'muted'),(value or '-','cyan' if value else 'muted')])
        lines.append([])
        lines.append([('OS MATCHES','purple')])
        for index, detail in enumerate(info['details'] or ['none']):
            lines.append([('  ' + str(index+1) + '. ','magenta_dim'),(detail,'bright' if index == 0 else 'text')])
        return lines

    def DrawDetails(self,canvas,y,x,h,w):
        host = self.host
        nemo = self.nemo
        canvas.Box(y,x,h,w,'DETAILS')
        pairs = [
            ('address',host.ip,'cyan'),
            ('hostname',host.hostname or '-','text'),
            ('mac',HostMac(host)[0],HostMac(host)[1]),
            ('vendor',HostVendor(host)[0],HostVendor(host)[1]),
        ]
        row = DrawKeyValues(canvas,y+2,x+3,w-6,pairs,10)
        result = self.port_result
        if result is not None:
            stress = {1:'1000 most common',2:'100 most common',3:'all 65535'}.get(nemo.port_stress,'')
            pairs = [
                ('protocol',result.protocol.upper(),'text'),
                ('ports',str(nemo.ports_to_scan) if nemo.ports_to_scan and result.protocol == 'tcp' else stress if result.protocol == 'tcp' else 'nmap default','text'),
                ('versions','yes (-sV)' if result.version_scan else 'no','text'),
            ]
            if result.ports is not None and not result.baseline:
                pairs.append(('changes','+' + str(len(result.opened)) + ' / -' + str(len(result.closed)) + ' since last scan','magenta' if result.Changed() else 'dim'))
            elif result.ports is not None:
                pairs.append(('changes','first scan of this host','dim'))
            canvas.Put(row+1,x+3,'SCAN','title_dim')
            DrawKeyValues(canvas,row+2,x+3,w-6,pairs,10)

    def Draw(self,canvas,y,x,h,w):
        host = self.host
        result = self.port_result
        tiles = [
            ('HOST',HostLabel(host.ip,host.hostname),'cyan'),
            ('SCAN',self.action_name,'text'),
            ('DURATION',FormatDuration(self.duration),'text'),
            ('FINISHED',FormatClock(self.finished),'text'),
        ]
        if result is not None and result.ports is not None:
            tiles.append(('OPEN PORTS',str(len(result.ports)),'amber'))
        DrawTiles(canvas,y,x+1,w-2,tiles)
        top = y + 4
        if self.notice:
            canvas.Segments(top,x+2,[(' ! ','badge_warn'),('  '+self.notice,'amber')],w-4)
            top += 2
        body_h = y + h - top
        panels = self.Panels()
        side_by_side = len(panels) == 2 and w >= 110
        details_w = 0
        if len(panels) == 1 and w >= 120:
            #### room for a panel with the details of the host and of the scan
            details_w = min(52,w//3)
            self.DrawDetails(canvas,top,x+w-1-details_w,body_h,details_w)
        for index, panel in enumerate(panels):
            if len(panels) == 1:
                px, py, pw, ph = x+1, top, w-2-(details_w+1 if details_w else 0), body_h
            elif side_by_side:
                left_w = (w - 3)*2//5
                px, py, pw, ph = (x+1, top, left_w, body_h) if index == 0 else (x+2+left_w, top, w-3-left_w, body_h)
            else:
                half = body_h//2
                px, py, pw, ph = (x+1, top, w-2, half) if index == 0 else (x+1, top+half, w-2, body_h-half)
            focus = index == self.focus and len(panels) > 1
            if panel == 'os':
                lines = self.OsLines()
                self.scrolls[index] = max(0,min(self.scrolls[index],max(0,len(lines)-(ph-3))))
                canvas.Box(py,px,ph,pw,'OPERATING SYSTEM',focus=focus)
                for row, line in enumerate(lines[self.scrolls[index]:self.scrolls[index]+ph-3]):
                    canvas.Segments(py+2+row,px+3,line,pw-6)
            else:
                if result.ports is None:
                    canvas.Box(py,px,ph,pw,'PORTS',focus=focus)
                    canvas.Put(py+2,px+3,result.error or 'Scan did not finish','red',pw-6)
                    if result.protocol == 'udp' and not Engine.IsRoot():
                        canvas.Put(py+3,px+3,'UDP scans need root: run NeMo with sudo.','amber',pw-6)
                    continue
                rows = PortRows(result,result.version_scan or result.protocol == 'udp')
                self.scrolls[index] = max(0,min(self.scrolls[index],max(0,len(rows)-(ph-4))))
                title = ('UDP' if result.protocol == 'udp' else 'TCP') + ' PORTS'
                DrawPortTable(canvas,py,px,ph,pw,rows,self.scrolls[index],title,'no open ports found',focus)


########## Settings ##########

class Setting:
    def __init__(self,key,label,kind,description,choices=None):
        self.key = key
        self.label = label
        self.kind = kind            #### 'choice', 'bool', 'int' or 'text'
        self.description = description
        self.choices = choices or []    #### [(value, label)] for 'choice'


SETTINGS = [
    Setting('network','Network','text','The network (or host) that is scanned, e.g. 192.168.1.0/24. '
            'Changing it starts from an empty host list.'),
    Setting('scan_type','Port scan type','choice','Simple port discovery, or version scan (nmap -sV) '
            'which also finds the software and version behind each port. Version scans are much slower.',
            [(1,'simple'),(2,'version (-sV)')]),
    Setting('port_stress','Ports to scan','choice','How many ports are scanned on every host: nmap\'s '
            '1000 most common ports, the 100 most common (fast), or all 65535 (very slow). '
            'Ignored when specific ports are set.',
            [(1,'normal (1000)'),(2,'fast (100)'),(3,'full (65535)')]),
    Setting('ports_to_scan','Specific ports','text','Specific ports and ranges, e.g. 22,80,443,8000-8100. '
            'Leave empty to use the setting above.'),
    Setting('scan_period','Scan period','int','Seconds between two scans of the monitors.'),
    Setting('send_mail','Mail alerts','bool','Send an email when a port opens or closes. Needs a '
            'SendMail.py file next to Nemo.py (see the readme).'),
]


class OptionsView(View):
    def __init__(self,nemo,validate):
        self.nemo = nemo
        self.validate = validate    #### validate(key, text) -> error text or None
        self.index = 0
        self.editor = None
        self.message = None

    def Title(self):
        return 'Options'

    def Keys(self):
        if self.editor is not None:
            return [('ENTER','save'),('ESC','cancel')]
        setting = SETTINGS[self.index]
        keys = [('↑↓','select')]
        if setting.kind in ('choice','bool'):
            keys.append(('←→','change'))
        keys.append(('ENTER','edit' if setting.kind in ('text','int') else 'change'))
        return keys + [('Q','back')]

    def Value(self,setting):
        value = getattr(self.nemo,setting.key)
        if setting.kind == 'choice':
            return dict(setting.choices).get(value,str(value))
        if setting.kind == 'bool':
            return 'on' if value else 'off'
        if setting.kind == 'int':
            return str(value) + ' s'
        return str(value) if value not in (None,'') else '(none)'

    def Apply(self,setting,value):
        error = self.validate(setting.key,value)
        if error:
            self.message = (error,'red')
            return False
        self.nemo.SetSetting(setting.key,value)
        self.message = (setting.label + ' set to ' + self.Value(setting),'green')
        return True

    def Cycle(self,setting,step):
        if setting.kind == 'bool':
            self.Apply(setting,not getattr(self.nemo,setting.key))
        elif setting.kind == 'choice':
            values = [value for value, label in setting.choices]
            current = getattr(self.nemo,setting.key)
            index = values.index(current) if current in values else 0
            self.Apply(setting,values[(index + step) % len(values)])

    def OnKey(self,key):
        setting = SETTINGS[self.index]
        if self.editor is not None:
            if key in KEY_ENTER:
                if self.Apply(setting,self.editor.text.strip()):
                    self.editor = None
            elif key == KEY_ESC:
                self.editor = None
                self.message = None
            else:
                self.editor.OnKey(key)
            return CONTINUE
        if key in (ord('q'),ord('Q'),KEY_ESC):
            return None
        if key in KEY_UP:
            self.index = (self.index - 1) % len(SETTINGS)
            self.message = None
        elif key in KEY_DOWN:
            self.index = (self.index + 1) % len(SETTINGS)
            self.message = None
        elif key == curses.KEY_LEFT:
            self.Cycle(setting,-1)
        elif key == curses.KEY_RIGHT:
            self.Cycle(setting,1)
        elif key in KEY_ENTER:
            if setting.kind in ('text','int'):
                value = getattr(self.nemo,setting.key)
                self.editor = LineEdit('' if value is None else value)
                self.message = None
            else:
                self.Cycle(setting,1)
        return CONTINUE

    def Draw(self,canvas,y,x,h,w):
        canvas.Backdrop(y,x,h,w)
        total_w = min(w - 4,118)
        left = x + (w - total_w)//2
        list_w = min(64,total_w*3//5)
        box_h = min(h - 2,len(SETTINGS)*2 + 6)
        canvas.Fill(y+1,left,box_h,list_w)
        canvas.Box(y+1,left,box_h,list_w,'SCAN SETTINGS',focus=True)
        row = y + 3
        for index, setting in enumerate(SETTINGS):
            selected = index == self.index
            canvas.Put(row,left+2,' '*(list_w-4),'sel' if selected else 'base')
            canvas.Put(row,left+3,('▶ ' if selected else '  ') + setting.label,'sel' if selected else 'text')
            value_x = left + 26
            if selected and self.editor is not None:
                self.editor.Draw(canvas,row,value_x,list_w-30)
            else:
                value = self.Value(setting)
                if setting.kind in ('choice','bool'):
                    value = '◂ ' + value + ' ▸'
                canvas.Put(row,value_x,value,'sel' if selected else 'cyan',list_w-30)
            row += 2
        if self.message:
            canvas.Put(y+box_h-1,left+3,self.message[0],self.message[1],list_w-6)

        side_x = left + list_w + 2
        side_w = total_w - list_w - 2
        if side_w >= 30:
            setting = SETTINGS[self.index]
            canvas.Fill(y+1,side_x,box_h,side_w)
            canvas.Box(y+1,side_x,box_h,side_w,setting.label.upper())
            row = y + 3
            for line in Wrap(setting.description,side_w-6):
                canvas.Put(row,side_x+3,line,'text')
                row += 1
            if setting.choices:
                row += 1
                for value, label in setting.choices:
                    current = value == getattr(self.nemo,setting.key)
                    canvas.Segments(row,side_x+3,[('● ' if current else '○ ','magenta' if current else 'muted'),(label,'bright' if current else 'dim')])
                    row += 1
        canvas.Put(y+box_h+2,left+3,'Settings apply to this session; the monitors pick them up on their next scan.','muted',total_w-6)


########## Pickers and messages ##########

#### Table of the networks to choose from. Returns a network (CIDR text), 'manual' or None.
def NetworkPicker(choices):
    kinds = {'interface':('interface','cyan'),'route':('route','magenta'),'hosts':('host routes','purple')}
    rows = []
    values = []
    for choice in choices:
        kind, style = kinds.get(choice.kind,(choice.kind,'text'))
        size = str(choice.network.num_addresses)
        if choice.kind == 'hosts' and choice.hosts > 1:
            size = str(choice.hosts) + ' hosts in ' + size
        down = '(down)' in choice.via
        rows.append([(choice.value,'muted' if down else 'bright'),(kind,'muted' if down else style),(choice.via,'muted' if down else 'dim'),(size,'amber')])
        values.append(choice.value)
    rows.append([('enter a network…','dim'),('manual','muted'),('type any network or host','muted'),('','muted')])
    values.append('manual')
    columns = [Column('network',20),Column('type',12),Column('reached through'),Column('addresses',18,'right')]
    return TableView('Networks',columns,rows,values,'CHOOSE A NETWORK TO SCAN',empty='No networks found')


#### Table of the hosts found. Returns a Host, 'rescan' or None.
def HostPicker(title,hosts):
    rows = []
    for host in hosts:
        mac, mac_style = HostMac(host)
        vendor, vendor_style = HostVendor(host)
        ports = KnownPorts(host)
        rows.append([(host.ip,'bright'),(host.hostname or '-','cyan' if host.hostname else 'muted'),(mac,mac_style),(vendor,vendor_style),
                     (str(len(ports)) if ports is not None else '-','amber' if ports else 'muted')])
    columns = [Column('address',16),Column('hostname'),Column('mac',20),Column('vendor'),Column('ports',6,'right')]
    return TableView(title,columns,rows,list(hosts),'SELECT A HOST  ·  ' + str(len(hosts)) + ' FOUND',
                     extra_keys={ord('r'):('rescan','search again')},empty='No hosts found. Press R to search again.')


#### Asks for a line of text. Returns it, or None on ESC.
class InputView(View):
    def __init__(self,title,prompt,text='',validate=None):
        self.title = title
        self.prompt = prompt
        self.editor = LineEdit(text)
        self.validate = validate
        self.error = None

    def Title(self):
        return self.title

    def Keys(self):
        return [('ENTER','ok'),('ESC','cancel')]

    def OnKey(self,key):
        if key in KEY_ENTER:
            text = self.editor.text.strip()
            self.error = self.validate(text) if self.validate else None
            return CONTINUE if self.error else text
        if key == KEY_ESC:
            return None
        self.editor.OnKey(key)
        self.error = None
        return CONTINUE

    def Draw(self,canvas,y,x,h,w):
        canvas.Backdrop(y,x,h,w)
        box_w = min(w-4,72)
        box_x = x + (w - box_w)//2
        box_y = y + max(1,h//2 - 5)
        canvas.Fill(box_y,box_x,8,box_w)
        canvas.Box(box_y,box_x,8,box_w,self.title.upper(),focus=True)
        canvas.Put(box_y+2,box_x+3,self.prompt,'text',box_w-6)
        self.editor.Draw(canvas,box_y+4,box_x+3,box_w-6)
        if self.error:
            canvas.Put(box_y+6,box_x+3,self.error,'red',box_w-6)


class MessageView(View):
    def __init__(self,title,lines,style='text'):
        self.title = title
        self.lines = lines
        self.style = style

    def Keys(self):
        return [('ANY KEY','continue')]

    def OnKey(self,key):
        return True

    def Draw(self,canvas,y,x,h,w):
        canvas.Backdrop(y,x,h,w)
        text = []
        for line in self.lines:
            text += Wrap(line,min(70,w-10))
        box_w = min(w-4,max(len(line) for line in text) + 8)
        box_h = len(text) + 4
        box_x = x + (w - box_w)//2
        box_y = y + max(1,(h - box_h)//2)
        canvas.Fill(box_y,box_x,box_h,box_w)
        canvas.Box(box_y,box_x,box_h,box_w,self.title.upper(),focus=True)
        for row, line in enumerate(text):
            canvas.Put(box_y+2+row,box_x+4,line,self.style)


def ValidNetwork(text):
    try:
        ipaddress.ip_network(text,strict=False)
        return None
    except ValueError:
        return 'Not a valid network or address (e.g. 192.168.1.0/24 or 10.0.0.5)'
