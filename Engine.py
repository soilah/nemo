## The scanning logic of NeMo, without any user interface: host discovery, port scans
## (with the changes since the previous scan) and OS detection. The results are plain
## objects, which the curses screens (Views.py) and the --informer text mode both show.

import os
import shutil
import threading
import time

#### Kinds of events, shown in the event logs
EVENT_UP = 'up'
EVENT_DOWN = 'down'
EVENT_OPEN = 'open'
EVENT_CLOSE = 'close'
EVENT_INFO = 'info'
EVENT_ERROR = 'error'


class Event:
    def __init__(self,kind,text):
        self.time = time.time()
        self.kind = kind
        self.text = text


#### A list of events that several threads can add to
class EventLog:
    def __init__(self,size=500):
        self.size = size
        self.events = []
        self.lock = threading.Lock()

    def Add(self,kind,text):
        with self.lock:
            self.events.append(Event(kind,text))
            del self.events[:-self.size]

    def Latest(self,count):
        with self.lock:
            return list(self.events[-count:]) if count > 0 else []

    def __len__(self):
        return len(self.events)


class PortResult:
    def __init__(self,ip,hostname,protocol):
        self.ip = ip
        self.hostname = hostname
        self.protocol = protocol
        self.ports = None          #### list of Host.Port, None if the scan did not finish
        self.opened = []           #### ports opened since the previous scan
        self.closed = []           #### ports closed since the previous scan
        self.baseline = True       #### there was no previous scan to compare with
        self.error = None
        self.version_scan = False  #### the ports have their software versions (nmap -sV)
        self.time = time.time()
        self.duration = 0.0

    def Changed(self):
        return bool(self.opened or self.closed)


class OsResult:
    def __init__(self,ip):
        self.ip = ip
        self.info = None           #### dict from NmapParser.ParseOsScan, None if nothing found
        self.host_up = False
        self.time = time.time()
        self.duration = 0.0


def IsRoot():
    return hasattr(os,'geteuid') and os.geteuid() == 0


def NmapAvailable(binary='nmap'):
    return shutil.which(binary) is not None


#### Finds the hosts of nemo.network. Returns (hosts, new_hosts, disconnected_hosts).
#### If the scan was stopped, the previous state is kept.
def Discover(nemo):
    status = nemo.network_status
    nemo.network_scanner.NetworkDiscovery(nemo.network)
    status.Update()
    return list(status.hosts), list(status.new_hosts), list(status.disconnected)


#### Scans the ports of a host (proto 'tcp' or 'udp'), saves them and compares them
#### with the previous scan (sending the mail notifications if enabled).
#### scan_type: 1 simple, 2 version scan; by default the one of the session.
def ScanPorts(nemo,ip,proto='tcp',scan_type=None):
    if scan_type is None:
        scan_type = nemo.scan_type
    status = nemo.network_status
    host = status.GetHostByIp(ip)
    result = PortResult(ip,host.hostname if host else '',proto)
    if host is None:
        result.error = 'Host is not in the network any more'
        return result

    started = time.time()
    if proto == 'udp':
        ports, protocol = nemo.network_scanner.UdpScan(ip,scan_type=0)
    else:
        ports, protocol = nemo.network_scanner.ServiceScan(ip,scan_type=scan_type)
        result.version_scan = str(scan_type) == '2'
    result.duration = time.time() - started
    result.protocol = protocol

    #### stopped or failed: do not touch the saved state, or every port would look closed
    if ports is None:
        result.error = 'Scan did not finish'
        return result

    host.ports = ports
    if protocol == 'tcp':
        host.ports_tcp = ports
    else:
        host.ports_udp = ports
    changes = host.CheckChanges(nemo.send_mail,protocol)
    host.SaveJson(protocol)

    result.ports = ports
    if protocol in changes:
        result.baseline = False
        result.opened, result.closed = changes[protocol]
    return result


#### Detects the OS of a host (needs root for nmap -O)
def DetectOs(nemo,ip):
    result = OsResult(ip)
    started = time.time()
    #### check that the host is up, trying up to 3 times
    for attempt in range(3):
        if nemo.network_scanner.IsHostUp(ip,progress=False):
            result.host_up = True
            break
        if nemo.network_status.stopped.is_set():
            return result
        time.sleep(1)
    result.info = nemo.network_scanner.OsScan(ip)
    result.duration = time.time() - started
    return result


#### Waits for seconds, or less if stop (an Event) is set or now() returns True.
#### Returns False if it was stopped.
def Wait(seconds,stop,now=None):
    end = time.time() + seconds
    while time.time() < end:
        if stop.is_set():
            return False
        if now is not None and now():
            return True
        time.sleep(0.1)
    return not stop.is_set()
