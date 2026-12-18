from ProMan import ProMan
import time
from Host import Host, Port
from SString import FindSubstr
import xml.etree.ElementTree as ET
import re
import threading
from Progress import ScanProgress

## This is an Nmap wrapper (hellooo)

#### Splits the hosts found by the last scan in new hosts and hosts that were
#### already known and finds which of the known hosts are not present any more.
def RefreshHosts(new_hosts,old_hosts):
    old_ips = [o_h.ip for o_h in old_hosts]
    found_ips = [n_h.ip for n_h in new_hosts]

    same_hosts = [n_h for n_h in new_hosts if n_h.ip in old_ips]
    only_new_hosts = [n_h for n_h in new_hosts if n_h.ip not in old_ips]
    disconnected = [o_h for o_h in old_hosts if o_h.ip not in found_ips]

    return only_new_hosts,same_hosts,disconnected


#### Returns the root of nmap's xml output or None if the output is not valid xml
#### (i.e. nmap was killed before finishing or failed to run).
def ParseXml(text):
    if text is None or text.strip() == '':
        return None
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        return None


class NmapParser:
    def __init__(self,network_status):
        self.network_status = network_status
    
    def ParseHostUp(self,result):
        nmap_xml_root = ParseXml(result)
        if nmap_xml_root is None:
            return False
        for host in nmap_xml_root.iter('host'):
            for status in host.iter('status'):
                if status.attrib.get('state') == 'up':
                    return True
        return False
    
    def ParsePingScan(self,result):
        self.result_text = result

        #### scan was interrupted or failed. Keep the previous state.
        nmap_xml_root = ParseXml(self.result_text)
        if nmap_xml_root is None:
            return

        self.network_status.disconnected = []
        self.network_status.new_hosts = []

        new_hosts = []
        host_id = 0

        for host in nmap_xml_root.iter('host'):
            mac = '____LOCALHOST____'
            mac_type = 'Unknown'
            ip = "x.x.x.x"
            hostname = ''
            for element in host:
                for field in element.iter('address'):
                    if field.attrib['addrtype'] == 'ipv4' and ip == "x.x.x.x":
                        ip = field.attrib['addr']
                    elif field.attrib['addrtype'] == 'mac':
                        mac = field.attrib['addr']
                        if 'vendor' in field.attrib.keys():
                            mac_type = field.attrib['vendor']
                for hname in element.iter('hostname'):
                    hostname = hname.attrib['name']
                    if hostname == ip:
                        hostname = ''
            #### skip hosts without an ipv4 address
            if ip == "x.x.x.x":
                continue
            new_hosts.append(Host([ip,hostname],mac=mac,mac_type=mac_type))

        ### Categorize the Hosts found as new,current or disconnected
        new_hosts, same_hosts, disconnected = RefreshHosts(new_hosts,self.network_status.hosts)
        curr_hosts = new_hosts + same_hosts
        self.network_status.disconnected = disconnected
        self.network_status.hosts = curr_hosts
        self.network_status.new_hosts = new_hosts
    
    #### Returns the open ports found and the protocol scanned.
    #### The ports are None if the scan was stopped or failed.
    def ParseServiceScan(self,res,scan_type=1):
        self.result_text = res

        protocol = 'tcp'
        if scan_type == 0:
            protocol = 'udp'
        
        if self.network_status.stopped.is_set():
            return None,protocol

        nmap_xml_root = ParseXml(self.result_text)
        if nmap_xml_root is None:
            return None,protocol

        #### udp ports that do not answer are reported as open|filtered
        open_states = ['open']
        if protocol == 'udp':
            open_states.append('open|filtered')

        ports = []
        
        for port_info in nmap_xml_root.iter('port'):
            state = 'open'
            for state_info in port_info.iter('state'):
                state = state_info.attrib.get('state','open')
            if state not in open_states:
                continue

            service = ''
            version = ''
            port = port_info.attrib['portid']
            version_prefix = ' '
            attributes = ['product','extrainfo','ostype']
            for field in port_info.iter('service'):
                service = field.attrib.get('name','')
                if 'version' in field.attrib.keys():
                    version = field.attrib['version']
                    version_prefix = ' - '

                for attr in attributes:
                    if attr in field.attrib.keys():
                        version += version_prefix + field.attrib[attr]

            ports.append(Port(port,None,service,version))
        
        return ports,protocol
    
    #### Returns a dict with the mac address and its vendor, the device type, the OS
    #### families/vendors/generations found ('running') and the best OS matches ('details',
    #### with nmap's accuracy). None if nothing was found (host down, another network, no root...).
    def ParseOsScan(self,res):
        self.result_text = res
        if self.network_status.stopped.is_set():
            return None

        nmap_xml_root = ParseXml(self.result_text)
        if nmap_xml_root is None:
            return None

        info = {'mac':'','vendor':'','device':'','running':'','details':[]}
        for address in nmap_xml_root.iter('address'):
            if address.attrib.get('addrtype') == 'mac':
                info['mac'] = address.attrib.get('addr','')
                info['vendor'] = address.attrib.get('vendor','')
                break

        device_types = []
        keywords = []
        for osclass in nmap_xml_root.iter('osclass'):
            device_type = osclass.attrib.get('type','')
            if device_type and device_type not in device_types:
                device_types.append(device_type)
            for attribute in ['vendor','osfamily','osgen']:
                value = osclass.attrib.get(attribute,'')
                if value and value not in keywords:
                    keywords.append(value)
        info['device'] = ', '.join(device_types)
        info['running'] = ' | '.join(keywords)

        for osmatch in nmap_xml_root.iter('osmatch'):
            name = osmatch.attrib.get('name','')
            accuracy = osmatch.attrib.get('accuracy')
            info['details'].append(name + (' ('+accuracy+'%)' if accuracy else ''))
            if len(info['details']) >= 3:
                break

        #### nothing found: the host is probably offline or in another network
        if not any([info['mac'],info['vendor'],info['device'],info['running'],info['details']]):
            return None
        return info
    
    # def ParseUdpScan(self,res):
    #     self.result_text = res

    #     if self.network_status.stopped.is_set():
    #         return

    #     udp_info = []
    #     nmap_xml_root = ET.fromstring(self.result_text)



#### nmap writes a <taskprogress .../> element in its xml output every time the
#### --stats-every interval passes. Each attribute is matched on its own, so their order does not matter.
TASK_RE = re.compile(r'<taskprogress\b[^>]*\btask="([^"]*)"')
PERCENT_RE = re.compile(r'<taskprogress\b[^>]*\bpercent="([0-9.]+)"')
REMAINING_RE = re.compile(r'<taskprogress\b[^>]*\bremaining="([0-9]+)"')

class NetworkScanner:
    def __init__(self,network_status,bin='nmap',proman=None):
        self.nmap_bin = bin
        #### use the process manager of the main program (if given), so that
        #### running scans can be killed when the user stops them
        self.proman = proman if proman is not None else ProMan()
        self.network_status = network_status
        self.parser = NmapParser(self.network_status)
        self.nmap_options = []
        #### called as progress_callback(state) while a scan runs, where state is the
        #### dict returned by Progress.ScanProgress.Snapshot(): every time nmap reports its
        #### progress and every progress_tick seconds in between (to animate it).
        #### It is called with None when the scan ends.
        self.progress_callback = None
        self.progress_context = None
        self.progress_interval = '1s'
        self.progress_tick = 0.1
    
    def SetOptions(self,options):
        self.nmap_options = options

    def SetProgressCallback(self,callback):
        self.progress_callback = callback

    #### Extra text about the scan, e.g. which host of the network is scanned
    def SetProgressContext(self,context):
        self.progress_context = context

    #### Runs an nmap command and returns its xml output.
    #### label describes the scan and kind is one of Progress.PHASES (how the progress is estimated).
    def RunScan(self,cmd,label,kind,progress=True):
        callback = self.progress_callback
        if callback is None or not progress:
            return self.proman.RunProcessWait(cmd)

        cmd = cmd + ['--stats-every',self.progress_interval]
        scan_progress = ScanProgress(label,kind,self.progress_context)
        #### the reports (output reader) and the animation (ticker) come from two threads
        lock = threading.Lock()
        done = threading.Event()

        def show():
            with lock:
                if done.is_set():
                    return
                try:
                    callback(scan_progress.Snapshot())
                except Exception:
                    #### a display problem must not break the scan
                    pass

        def on_line(line):
            if '<taskprogress' not in line:
                return
            task = TASK_RE.search(line)
            percent = PERCENT_RE.search(line)
            remaining = REMAINING_RE.search(line)
            with lock:
                scan_progress.Report(task.group(1) if task else '',
                                     float(percent.group(1)) if percent else None,
                                     int(remaining.group(1)) if remaining else None)
            show()

        def tick():
            while not done.wait(self.progress_tick):
                show()

        show()
        ticker = threading.Thread(target=tick,daemon=True)
        ticker.start()
        try:
            return self.proman.RunProcessWait(cmd,line_callback=on_line)
        finally:
            with lock:
                done.set()
            ticker.join()
            try:
                callback(None)
            except Exception:
                pass
    
    def IsHostUp(self,ip,progress=True):
        cmd = []
        cmd.append(self.nmap_bin)
        cmd.append('-sP')
        cmd.append(ip)
        cmd.append('-oX')
        cmd.append('-')

        return self.parser.ParseHostUp(self.RunScan(cmd,'Checking if '+ip+' is up','hostup',progress))
   
    def NetworkDiscovery(self,network):
        cmd = []
        cmd.append(self.nmap_bin)
        cmd.append('-sP') ## Ping scan, just check if hosts are up
        cmd.append(network)
        cmd.append('-oX')
        cmd.append('-')

        ## ececute the command and pass it to the parser
        self.parser.ParsePingScan(self.RunScan(cmd,'Searching for hosts on '+str(network),'discovery'))
    
    def ServiceScan(self,ip,scan_type=1):
        cmd=[]
        cmd.append(self.nmap_bin)
        if str(scan_type) == str(2):
            cmd.append("-sV")
            # cmd.append("-Pn")
        cmd.append(ip)
        for opt in self.nmap_options:
            cmd.append(opt)
        cmd.append('-oX')
        cmd.append('-')
        
        if str(scan_type) == str(2):
            label, kind = 'Version scan of '+ip, 'version'
        else:
            label, kind = 'Port scan of '+ip, 'ports'
        return self.parser.ParseServiceScan(self.RunScan(cmd,label,kind),scan_type=scan_type)
    
    def OsScan(self,ip):
            
        cmd=[]
        cmd.append(self.nmap_bin)
        cmd.append('-O')
        cmd.append('-Pn')
        cmd.append(ip)
        cmd.append('-oX')
        cmd.append('-')

        return self.parser.ParseOsScan(self.RunScan(cmd,'OS detection on '+ip,'os'))
    
    def UdpScan(self,ip,scan_type=0):
        
        cmd = []
        cmd.append(self.nmap_bin)
        cmd.append('-sU')
        cmd.append('-Pn')
        cmd.append(ip)
        cmd.append('-oX')
        cmd.append('-')

        return self.parser.ParseServiceScan(self.RunScan(cmd,'UDP scan of '+ip,'udp'),scan_type=scan_type)
