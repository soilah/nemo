## Finds the networks that can be scanned from this machine:
##  - the networks of its interfaces (ip addr), as before
##  - the networks that it has routes to (ip route show table all). These are reachable
##    without being on an interface: e.g. a tailscale interface only has 100.64.0.25/32,
##    but its routing table (table 52) has routes to the subnets that tailscale gives access to.

import ipaddress
import json
import subprocess

#### Host routes (/32) of the same device and table are shown as one network: the smallest
#### one that contains them, if it is not much bigger than the hosts (e.g. tailscale peers).
#### Host routes are grouped by their /24, so that hosts far apart are not joined in a huge network.
HOST_GROUP_PREFIX = 24
LABEL_NETWORK_WIDTH = 19


class NetworkChoice:
    def __init__(self,value,network,kind,description,via='',hosts=0):
        self.value = value             #### what is scanned (given to nmap)
        self.network = network         #### ipaddress.IPv4Network
        self.kind = kind               #### 'interface', 'route' or 'hosts'
        self.description = description
        self.via = via                 #### how it is reached: interface, or gateway/device/table
        self.hosts = hosts             #### for 'hosts': the number of host routes

    def Label(self):
        size = ''
        if self.network.prefixlen < 32:
            size = ' [' + str(self.network.num_addresses) + ' addresses]'
        return self.value.ljust(LABEL_NETWORK_WIDTH) + ' ' + self.description + size


def RunCommand(cmd):
    try:
        out = subprocess.run(cmd,capture_output=True,text=True,timeout=5)
        return out.stdout if out.returncode == 0 else ''
    except (OSError,subprocess.SubprocessError):
        return ''


#### ip's json output (-j). Old versions of ip do not have it: then the text output is
#### parsed into the same structure (only the fields used here).
def RunIp(args):
    try:
        data = json.loads(RunCommand(['ip','-j','-4'] + args) or 'null')
    except ValueError:
        data = None
    if isinstance(data,list):
        return data
    if args[0] == 'addr':
        return ParseAddrText(RunCommand(['ip','-o','-4','addr','show']))
    return ParseRouteText(RunCommand(['ip','-4','route','show','table','all']))


#### lines like: 2: enp0s31f6    inet 88.197.85.225/22 brd 88.197.87.255 scope global enp0s31f6
def ParseAddrText(text):
    links = []
    for line in text.splitlines():
        words = line.split()
        if len(words) < 4 or words[2] != 'inet':
            continue
        local, _, prefix = words[3].partition('/')
        links.append({'ifname':words[1],'flags':[],
                      'addr_info':[{'family':'inet','local':local,'prefixlen':int(prefix or 32)}]})
    return links


ROUTE_TYPES = ['unicast','local','broadcast','multicast','unreachable','blackhole','prohibit','throw','nat','anycast']

#### lines like: 10.11.12.0/24 dev tailscale0 table 52
####             local 127.0.0.1 dev lo table local proto kernel scope host src 127.0.0.1
def ParseRouteText(text):
    routes = []
    for line in text.splitlines():
        words = line.split()
        if not words:
            continue
        route = {'flags':[]}
        if words[0] in ROUTE_TYPES:
            route['type'] = words.pop(0)
        if not words:
            continue
        route['dst'] = words.pop(0)
        while words:
            word = words.pop(0)
            if word in ('via','dev','table') and words:
                route[{'via':'gateway'}.get(word,word)] = words.pop(0)
            elif word == 'linkdown':
                route['flags'].append(word)
        routes.append(route)
    return routes


def Usable(network):
    return not (network.is_loopback or network.is_multicast or network.is_unspecified
                or network.is_reserved or network.is_link_local)


def InterfaceNetworks():
    choices = []
    for link in RunIp(['addr','show']):
        name = link.get('ifname','?')
        down = link.get('operstate') == 'DOWN' or 'NO-CARRIER' in link.get('flags',[])
        for address in link.get('addr_info',[]):
            if address.get('family') != 'inet' or 'local' not in address:
                continue
            interface = ipaddress.ip_interface(address['local'] + '/' + str(address.get('prefixlen',32)))
            if not Usable(interface.network):
                continue
            via = name + (' (down)' if down else '')
            #### the address of the interface with its prefix, as nemo always did (nmap scans the whole network)
            choices.append(NetworkChoice(str(interface),interface.network,'interface','interface ' + via,via))
    return choices


def RouteDescription(route,table):
    description = ''
    if route.get('gateway'):
        description += ' via ' + route['gateway']
    if route.get('dev'):
        description += ' dev ' + route['dev']
    if table != 'main':
        description += ' table ' + table
    if 'linkdown' in route.get('flags',[]):
        description += ' (link down)'
    return description


def RouteNetworks(known_networks):
    routes = []
    hosts = {}   #### (dev, table, gateway) -> [(address, route)]
    seen = set(known_networks)

    for route in RunIp(['route','show','table','all']):
        #### only normal routes: not local, broadcast, unreachable, blackhole...
        if route.get('type','unicast') != 'unicast':
            continue
        table = str(route.get('table','main'))
        if table == 'local' or route.get('dst') in (None,'default'):
            continue
        try:
            network = ipaddress.ip_network(route['dst'],strict=False)
        except ValueError:
            continue
        if network.version != 4 or not Usable(network):
            continue
        #### already reachable through an interface network: nothing new to scan
        if any(network.subnet_of(known) for known in known_networks):
            continue

        if network.prefixlen == 32:
            key = (route.get('dev'),table,route.get('gateway'))
            hosts.setdefault(key,[]).append((network.network_address,route))
            continue
        if network in seen:
            continue
        seen.add(network)
        via = RouteDescription(route,table).strip()
        routes.append(NetworkChoice(str(network),network,'route','route ' + via,via))

    for (dev, table, gateway), addresses in hosts.items():
        groups = {}
        for address, route in addresses:
            groups.setdefault(ipaddress.ip_network(str(address) + '/' + str(HOST_GROUP_PREFIX),strict=False),[]).append((address,route))
        for group in groups.values():
            group.sort()
            first, route = group[0]
            last = group[-1][0]
            #### smallest network that contains all the hosts of the group
            network = ipaddress.ip_network(str(first) + '/32')
            while last not in network:
                network = network.supernet()
            if network in seen or any(network.subnet_of(other) for other in seen):
                continue
            seen.add(network)
            if len(group) == 1:
                choices_description = 'host route' + RouteDescription(route,table)
                value = str(network)
            else:
                choices_description = str(len(group)) + ' host routes' + RouteDescription(route,table)
                value = str(network)
            routes.append(NetworkChoice(value,network,'hosts',choices_description,
                                        RouteDescription(route,table).strip(),len(group)))

    #### routes of the main table first, then by network
    routes.sort(key=lambda choice: (' table ' in choice.description, choice.network))
    return routes


#### Every network that can be scanned: interface networks first, then the routed ones
def AvailableNetworks():
    interfaces = InterfaceNetworks()
    return interfaces + RouteNetworks([choice.network for choice in interfaces])
