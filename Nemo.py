## NeMo (Network Monitor): monitors a network with nmap.
##
## This file holds the settings of a session (Nemo), the state of the network (NetworkStatus),
## the command line arguments and the start of the program. The curses interface is in
## Ui.py / Views.py (with the flows of informer.py and analyzer.py), the scans in Engine.py.

import os
import re
import sys
import sched
import time
import curses
import shutil
import argparse
import ipaddress
from threading import Event, Lock

from ProMan import ProMan
from NetworkScanner import NetworkScanner
from Host import *
import Engine
import LocalNetworks
import Progress


class Nemo:
    def __init__(self,mode):
        self.main_lock = Lock()
        self.thread_lock = Lock()

        self.settings = None
        self.NORMAL = 0
        self.NOFANCY = 1
        self.DAEMON = 2
        self.INFORMER = 3

        self.SCAN_STRESS_NORMAL = 1
        self.SCAN_STRESS_FAST = 2
        self.SCAN_STRESS_FULL = 3


        #### General options
        self.settings_bindings = dict()
        self.setting = None

        self.network = None
        self.netmask = None
        self.dns_server = None
        self.AddSetting('network',self.network)
        self.AddSetting('netmask',self.netmask)
        self.AddSetting('dns_server',self.dns_server)
        

        self.nmap_options = []

        #### Fancy terminal with colors (ncurses) ####
        self.fancy = True

        #### These Arguments are used by the **** INFORMER **** switch ####
        #### Scan type to use when port scanning (required by informer switch) ####
        self.scan_type = 1
        self.scan_period = 30
        self.port_stress = 1
        self.ports_to_scan = None

        self.send_mail = True

        #### add these settings to the binder
        #### Scan type Parameters
        self.AddSetting('scan_type',self.scan_type)
        self.AddSetting('scan_period',self.scan_period)
        self.AddSetting('port_stress',self.port_stress)
        self.AddSetting('ports_to_scan',self.ports_to_scan)

        #### Informer parameters
        self.AddSetting('send_mail',self.send_mail)

        self.mode = mode
        self.network_status = None
        #### state of the running nmap scan (Progress.ScanProgress.Snapshot), shown by the screens
        self.progress_state = None
        self.network_scanner = None
        self.proman = None


        if self.mode[0] == self.INFORMER:
            self.fancy = False

        self.scan_type = self.mode[2]
        self.scan_period = self.mode[3]
        self.port_stress = self.mode[4]
        self.ports_to_scan = self.mode[5]
        self.UpdateNmapOptions()

    def UpdateNmapOptions(self):
        options = []

        ports = self.ports_to_scan
        if isinstance(ports,(list,tuple)):
            ports = ','.join([str(p) for p in ports])

        #### specific ports override the port stress option
        if ports is not None and str(ports).strip() not in ['','None']:
            ports = str(ports).strip()
            if ports.startswith('-p'):
                ports = ports[2:].strip()
            options.append('-p'+ports)
        elif self.port_stress == self.SCAN_STRESS_FAST:
            options.append('-F') 
        elif self.port_stress == self.SCAN_STRESS_FULL:
            options.append('-p1-65535')

        #### the list is shared with the network scanner, so it is changed in place
        self.nmap_options[:] = options
        
        #### append netmask to (network) ip if not provided ####
        if self.network is not None and self.netmask is not None:
            if '/' not in self.network:
                self.network += '/'+str(self.netmask).strip('/')

    
    def AddSetting(self,key,value):
        self.settings_bindings[key] = value
    
    def GetSetting(self,key):
        return self.settings_bindings[key]

    #### Values coming from the settings menu are text typed by the user,
    #### so they are converted to the type that each setting expects.
    def NormalizeSetting(self,key,value):
        if key in ['scan_type','scan_period','port_stress']:
            try:
                value = int(value)
            except (TypeError, ValueError):
                return getattr(self,key)
            if key == 'scan_type' and value not in [1,2]:
                return getattr(self,key)
            if key == 'port_stress' and value not in [1,2,3]:
                return getattr(self,key)
            if key == 'scan_period' and value < 1:
                return getattr(self,key)
        elif key == 'send_mail':
            if isinstance(value,str):
                value = value.strip().lower() in ['true','1','yes','on']
            else:
                value = bool(value)
        elif key in ['network','netmask','dns_server','ports_to_scan']:
            if isinstance(value,bool):
                value = str(int(value))
            if isinstance(value,str) and value.strip() in ['','None']:
                value = None
        return value
    
    def SetSetting(self,key,value):
        value = self.NormalizeSetting(key,value)
        if key == 'network' and value is not None and value != self.network:
            #### the netmask comes with the network (none for a single host)
            self.netmask = value.split('/')[1] if '/' in value else None
            self.settings_bindings['netmask'] = self.netmask
            #### the hosts found belong to the previous network
            if self.network_status is not None:
                self.network_status.Clear()
                self.network_status.network = value
        setattr(self,key,value)
        self.settings_bindings[key] = value
        self.UpdateNmapOptions()
    
    def SetSettings(self,settings):
        for key,value in settings.items():
            value = self.NormalizeSetting(key,value)
            setattr(self,key,value)
            self.settings_bindings[key] = value
            #### show the value that is actually used in the settings menu
            settings[key] = value
        self.UpdateNmapOptions()
    # def ChangeMember(self,member,value):
    #     member = value

    def SetNetworkStatus(self,network_status):
        self.network_status = network_status
    
    def SetNetworkScanner(self,network_scanner):
        self.network_scanner = network_scanner
    
    def SetProMan(self,proman):
        self.proman = proman
    
    def SetScanType(self,scan_type):
        self.scan_type = scan_type

    def AddSettings(self,settings):
        self.settings = settings

#### Main Class of the program that holds info about all hosts in
#### the network, their ports, their hostname etc...

class NetworkStatus(object):
    def __init__(self,network,port):
        self.connected = False
        # self.client_socket = socket.socket()        
        self.hosts = []
        self.disconnected = []
        self.new_hosts = []
        self.numHosts = 0
        self.network = network
        self.s = sched.scheduler(time.time, time.sleep)
        #self.port = port #port to connect to monitor
        #self.monitor_fd = self.ConnectToMonitor()
        self.host_files = None
        self.host_json_data = []
        self.InitJson()
        # self.stopped = False
        self.stopped = Event()
    
    def GetHostByIp(self,ip):
        for host in self.hosts:
            if ip == host.ip:
                return host
        return None
    
    def Clear(self):
        self.hosts = []
        self.disconnected = []
        self.new_hosts = []
        self.numHosts = 0
    
    def SortHosts(self):
        ip_list = sorted([h.ip for h in self.hosts],key=ipaddress.IPv4Address)

        temp_hosts = []
        for ip in ip_list:
            for host in self.hosts:
                if ip == host.ip:
                    temp_hosts.append(host)
        
        self.hosts = temp_hosts

    def Update(self):
        self.numHosts = len(self.hosts)
        for host in self.hosts:
            host.LoadJsonData()
        
        self.SortHosts()
    
    def FirstTimeInit(self):
        networks_path = os.getcwd()+'/Networks'
        os.makedirs(networks_path+'/tcp',exist_ok=True)
        os.makedirs(networks_path+'/udp',exist_ok=True)


    #### Every network scanned, has its own folder placed inside the 'Networks' folder ####
    def InitJson(self):
        networks_path = os.getcwd()+'/Networks'
        #### make sure that the directories exist (create folder etc)
        self.FirstTimeInit()
        self.host_files = next(os.walk(networks_path), (None, None, []))[2]  # [] if no file
        for host in self.hosts:
            host.LoadJsonData()


def ParseArguments():
    parser = argparse.ArgumentParser(prog='net_status',description='A network monitor/analyzer')
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument('--nofancy',action='store_true',help='Show classic terminal output (without curses)')
    mode_group.add_argument('--daemon',action='store_true',help='Run in background')
    mode_group.add_argument('--informer',action='store_true',help='Monitor for opened/closed ports and report to admin')
    parser.add_argument('--network',action='store',help='The network to scan. Required with --informer option')
    parser.add_argument('--port-scan-type',choices=['simple','version'],help='simple for simple port discovery, version for version scan (-sV). Default is simple.')
    parser.add_argument('--scan-period',action='store',type=int,help='Time in seconds after which the port scan will be repeated. Default is 30 seconds')
    parser.add_argument('--port-stress',choices=['normal','fast','full'],help='Number of ports to be scanned. Default is normal (1000) ports. Fast scans less than 1000 and full scans all 65535 ports (slow).')
    parser.add_argument('--ports',metavar='PORTS',nargs='+',help='Specific ports or port ranges to scan. Ex: --ports 22 80 5001, --ports 1-65535')
    args = parser.parse_args()

    mode = 0
    if args.nofancy:
        parser.error('--nofancy is not implemented yet. Use --informer for output without curses.')
    elif args.daemon:
        parser.error('--daemon is not implemented yet.')
    elif args.informer:
        mode = 3
        if args.network is None:
            parser.error('--network option is required with the --informer switch')

    #### GENERAL options
    scan_period = 30
    port_stress = 1

    if args.scan_period is not None:
        if args.scan_period < 1:
            parser.error('--scan-period must be a positive number of seconds.')
        scan_period = int(args.scan_period)

    #### simple port discovery, unless version scan is requested
    scan_type = 1
    if args.port_scan_type == 'version':
        scan_type = 2

    if args.port_stress is not None:
        if args.ports is not None:
            parser.error('--ports option cannot be used alongside with --port-stress option.')
        if args.port_stress == 'fast':
            port_stress = 2
        elif args.port_stress == 'full':
            port_stress = 3

    ports = None
    if args.ports is not None:
        port_list = []
        for port_arg in args.ports:
            port_list += [p for p in port_arg.split(',') if p != '']
        error = PortsError(','.join(port_list))
        if error:
            parser.error(error)
        ports = ','.join(port_list)

    return mode,args.network,scan_type,scan_period,port_stress,ports

#### Returns an error text if text is not a valid list of ports and port ranges (22,80,8000-8100)
def PortsError(text):
    for port in [p.strip() for p in str(text).split(',') if p.strip() != '']:
        valid = re.fullmatch(r'(\d{1,5})(-(\d{1,5}))?',port)
        if valid is not None:
            first = int(valid.group(1))
            last = int(valid.group(3)) if valid.group(3) is not None else first
            valid = 1 <= first <= last <= 65535
        if not valid:
            return 'invalid port or port range: '+port
    return None


#### Checks a value typed in the settings screen. Returns an error text or None.
def ValidateSetting(key,value):
    text = str(value).strip()
    if key == 'network':
        try:
            ipaddress.ip_network(text,strict=False)
        except ValueError:
            return 'Not a valid network or address (e.g. 192.168.1.0/24)'
    elif key == 'scan_period':
        if not text.isdigit() or int(text) < 1:
            return 'The scan period is a number of seconds (1 or more)'
    elif key == 'ports_to_scan':
        error = PortsError(text)
        if error:
            return error.capitalize() + ' (e.g. 22,80,8000-8100)'
    return None


########## Without curses (--informer switch) ##########

#### Shows the progress of the running scan on one line of stderr (only if it is a terminal),
#### so that it does not get mixed with the results on stdout
def ShowCliProgress(state):
    if not sys.stderr.isatty():
        return
    if state is None:
        sys.stderr.write('\r\x1b[K')
    else:
        width = shutil.get_terminal_size().columns - 1
        sys.stderr.write('\r' + Progress.RenderAnsi(Progress.Render(state,width,with_label=True)) + '\x1b[K')
    sys.stderr.flush()


def PrintPortResult(result):
    print('PORT INFO FOR ' + result.ip + (' (' + result.hostname + ')' if result.hostname else ''),flush=True)
    if result.ports is None:
        print(result.error or 'Scan did not finish',flush=True)
    elif not result.ports:
        print('No scanned ports open',flush=True)
    opened = set(p.num for p in result.opened)
    for port in result.ports or []:
        print(('+ ' if port.num in opened else '') + port.num + '/' + result.protocol,flush=True)
        line = 'Service: ' + (port.service or '')
        if result.version_scan and port.version:
            line += '  ' + port.version
        print(line,flush=True)
    for port in result.closed:
        print('- ' + port.num + '/' + result.protocol + ' closed (' + (port.service or '') + ')',flush=True)
    print('',flush=True)


#### The Network Port Scan without curses: prints the ports of every host, every scan period
def CliInformer(nemo):
    scanner = nemo.network_scanner
    stop = nemo.network_status.stopped
    while not stop.is_set():
        hosts, new_hosts, gone = Engine.Discover(nemo)
        for index, host in enumerate(hosts):
            if stop.is_set():
                return
            scanner.SetProgressContext('[host ' + str(index+1) + '/' + str(len(hosts)) + ']')
            try:
                if not scanner.IsHostUp(host.ip,progress=False):
                    continue
                PrintPortResult(Engine.ScanPorts(nemo,host.ip))
            finally:
                scanner.SetProgressContext(None)
        Engine.Wait(int(nemo.scan_period),stop)


########## With curses ##########

def ChooseNetwork(app,nemo):
    import Views
    while True:
        choice = app.Run(Views.NetworkPicker(LocalNetworks.AvailableNetworks()))
        if choice is None:
            return False
        if choice == 'manual':
            choice = app.Run(Views.InputView('Network','Network or host to scan, e.g. 192.168.1.0/24 or 10.0.0.5:',
                                             validate=Views.ValidNetwork))
            if choice is None:
                continue
        nemo.SetSetting('network',choice)
        return True


def MainMenu(app,nemo):
    import Ui
    import Views
    import informer
    import analyzer
    items = [
        Ui.MenuItem('Informer','informer','Monitors that keep scanning and show what changes: hosts that join '
                    'or leave the network, ports that open or close (with email alerts), and the status '
                    'or ports of a single host.'),
        Ui.MenuItem('Analyzer','analyzer','Looks at one host in depth, once: open ports and services, '
                    'software versions, operating system, UDP ports.'),
        Ui.MenuItem('Options','options','Scan settings of this session: port scan type, which ports, '
                    'scan period, mail alerts, network.'),
        Ui.MenuItem('Change Network','network','Choose another network to scan, from the interfaces and the '
                    'routes of this machine, or type one.'),
        Ui.MenuItem('Exit','exit','Quit NeMo.'),
    ]
    menu = Ui.MenuView('',items,'MAIN MENU',logo=True,side_info=lambda: Ui.SessionInfo(nemo),back_label='quit')
    while True:
        choice = app.Run(menu)
        if choice == 'informer':
            informer.Informer(app,nemo)
        elif choice == 'analyzer':
            analyzer.Analyzer(app,nemo)
        elif choice == 'options':
            app.Run(Views.OptionsView(nemo,ValidateSetting))
        elif choice == 'network':
            ChooseNetwork(app,nemo)
        elif choice == 'exit':
            return
        elif choice is None and app.Run(Ui.ConfirmView('Exit','Quit NeMo?')):
            return


def RunTui(screen,nemo):
    import Ui
    import Views
    app = Ui.App(screen,nemo)
    if not Engine.NmapAvailable(nemo.network_scanner.nmap_bin):
        app.Run(Views.MessageView('nmap not found',['NeMo uses nmap for all its scans, but it is not installed '
                                  'or not in the PATH.','Install it (e.g. sudo apt install nmap) and start NeMo again.'],'amber'))
        return
    if not ChooseNetwork(app,nemo):
        return
    MainMenu(app,nemo)


def StartNemo(nemo):
    mode = nemo.mode
    network_status = NetworkStatus(mode[1],None)
    network_scanner = NetworkScanner(network_status,proman=nemo.proman)
    network_scanner.SetOptions(nemo.nmap_options)
    nemo.SetNetworkStatus(network_status)
    nemo.SetNetworkScanner(network_scanner)

    if mode[0] == nemo.INFORMER:
        nemo.SetSetting('network',mode[1])
        network_scanner.SetProgressCallback(ShowCliProgress)
        try:
            CliInformer(nemo)
        except KeyboardInterrupt:
            network_status.stopped.set()
            nemo.proman.KillProcesses()
            ShowCliProgress(None)
        return

    #### the screens read the progress of the scans from nemo.progress_state
    network_scanner.SetProgressCallback(lambda state: setattr(nemo,'progress_state',state))
    os.environ.setdefault('ESCDELAY','25')
    try:
        curses.wrapper(RunTui,nemo)
    except KeyboardInterrupt:
        pass
    finally:
        #### do not leave nmap running
        network_status.stopped.set()
        nemo.proman.KillProcesses()


if __name__ == "__main__":
    mode = ParseArguments()
    proman = ProMan()
    nemo = Nemo(mode)
    nemo.SetProMan(proman)
    StartNemo(nemo)
