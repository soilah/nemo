## The Analyzer mode: scans one host in depth, once.

import time

import Engine
import Ui
import Views
from Ui import MenuItem, MenuView

SERVICE_SCAN = 1
VERSION_SCAN = 2
OS_DETECTION = 3
OS_AND_SERVICES = 4
UDP_SCAN = 5

NAMES = {
    SERVICE_SCAN: 'Service Scan',
    VERSION_SCAN: 'Version Scan',
    OS_DETECTION: 'OS Detection',
    OS_AND_SERVICES: 'OS + Services',
    UDP_SCAN: 'UDP Scan',
}
NEEDS_ROOT = (OS_DETECTION,OS_AND_SERVICES,UDP_SCAN)


def Actions():
    root_style = 'badge_ok' if Engine.IsRoot() else 'badge_warn'
    return [
        MenuItem('Service Port Scan',SERVICE_SCAN,'Finds the open TCP ports of the host and the service '
                 'behind each one. Uses the ports setting of the session (Options).'),
        MenuItem('Service Version Port Scan',VERSION_SCAN,'Like the service scan, and also finds the '
                 'software and version of every service (nmap -sV). Slower.'),
        MenuItem('OS Detection',OS_DETECTION,'Finds the MAC address, the device type and the operating '
                 'system of the host (nmap -O). Needs root.','ROOT',root_style),
        MenuItem('OS Detection/Service Scan',OS_AND_SERVICES,'OS detection, then a service port scan, '
                 'shown side by side. Needs root.','ROOT',root_style),
        MenuItem('UDP Scan',UDP_SCAN,'Finds the open UDP ports (nmap -sU). Needs root, and is slow: '
                 'closed UDP ports often do not answer.','ROOT',root_style),
        MenuItem('Back',None,'Back to the list of hosts.'),
    ]


def Analyzer(app,nemo):
    with app.Section('Analyzer'):
        while True:
            stopped, result = app.RunTask('Analyzer','Searching for hosts on ' + str(nemo.network),Engine.Discover,nemo)
            if stopped or result is None:
                return
            hosts = result[0]
            while True:
                host = app.Run(Views.HostPicker('Hosts',hosts))
                if host is None:
                    return
                if host == 'rescan':
                    break
                AnalyzeHost(app,nemo,host)


def AnalyzeHost(app,nemo,host):
    info = lambda: [('address',host.ip,'cyan'),('hostname',host.hostname or '-','text'),
                    ('mac',Views.HostMac(host)[0],Views.HostMac(host)[1]),('vendor',Views.HostVendor(host)[0],Views.HostVendor(host)[1]),
                    ('privileges','root' if Engine.IsRoot() else 'user','green' if Engine.IsRoot() else 'amber')]
    menu = MenuView(host.ip,Actions(),'ANALYZE ' + host.ip,side_info=info,side_title='HOST')
    while True:
        action = app.Run(menu)
        if action is None:
            return
        while RunAction(app,nemo,host,action) == 'again':
            pass


#### Runs a scan of the Analyzer and shows its results.
#### Returns 'again' to run it again, or 'back'.
def RunAction(app,nemo,host,action):
    def Work():
        port_result = os_result = None
        if action in (OS_DETECTION,OS_AND_SERVICES):
            os_result = Engine.DetectOs(nemo,host.ip)
            if nemo.network_status.stopped.is_set():
                return None
        if action in (SERVICE_SCAN,VERSION_SCAN,OS_AND_SERVICES):
            port_result = Engine.ScanPorts(nemo,host.ip,scan_type=VERSION_SCAN if action == VERSION_SCAN else SERVICE_SCAN)
        elif action == UDP_SCAN:
            port_result = Engine.ScanPorts(nemo,host.ip,'udp')
        return port_result, os_result

    messages = {
        SERVICE_SCAN: 'Scanning the TCP ports of ',
        VERSION_SCAN: 'Scanning the TCP ports and service versions of ',
        OS_DETECTION: 'Detecting the operating system of ',
        OS_AND_SERVICES: 'Detecting the operating system, then scanning the ports of ',
        UDP_SCAN: 'Scanning the UDP ports of ',
    }
    started = time.time()
    stopped, result = app.RunTask(NAMES[action],messages[action] + Views.HostLabel(host.ip,host.hostname),Work)
    if stopped or result is None:
        return 'back'
    port_result, os_result = result
    notice = None
    if action in NEEDS_ROOT and not Engine.IsRoot():
        notice = 'This scan needs root privileges, so its results are probably empty. Run NeMo with sudo.'
    view = Views.AnalyzerResultView(nemo,host,NAMES[action],port_result,os_result,notice,time.time()-started)
    return app.Run(view)
