## The Informer mode: monitors that scan again and again and show what changes.

import Engine
import Ui
import Views
from Ui import MenuItem, MenuView


def Informer(app,nemo):
    items = [
        MenuItem('Simple Network Scan','network',
                 'Finds the hosts of the network every scan period and shows them as a grid of '
                 'cards: address, hostname, MAC address and vendor, and the ports known from the '
                 'last port scan. Hosts that join or leave the network are highlighted and logged.'),
        MenuItem('Network Port Scan','ports',
                 'Scans the ports of every host of the network, one after the other, every scan '
                 'period. Ports that open or close since the previous scan are highlighted, logged, '
                 'and sent by email when mail alerts are on.'),
        MenuItem('Specific Host Monitor','host',
                 'Watches one host: whether it is online (checked every second, with a heartbeat '
                 'and its availability), or its open ports (scanned every scan period).'),
        MenuItem('Back',None,'Back to the main menu.'),
    ]
    menu = MenuView('Informer',items,'INFORMER',side_info=lambda: Ui.SessionInfo(nemo))
    with app.Section('Informer'):
        while True:
            choice = app.Run(menu)
            if choice is None:
                return
            if choice == 'network':
                app.Run(Views.NetworkView(nemo))
            elif choice == 'ports':
                app.Run(Views.PortsView(nemo))
            elif choice == 'host':
                HostMonitor(app,nemo)


def HostMonitor(app,nemo):
    with app.Section('Host Monitor'):
        while True:
            stopped, result = app.RunTask('Host Monitor','Searching for hosts on ' + str(nemo.network),Engine.Discover,nemo)
            if stopped or result is None:
                return
            hosts = result[0]
            while True:
                host = app.Run(Views.HostPicker('Hosts',hosts))
                if host is None:
                    return
                if host == 'rescan':
                    break
                ChooseMonitor(app,nemo,host)


def ChooseMonitor(app,nemo,host):
    items = [
        MenuItem('Status Monitor (Up/Down)','status',
                 'Checks every second whether ' + host.ip + ' answers, and shows since when it is '
                 'online or offline, its availability and a heartbeat of the last checks.'),
        MenuItem('Port Monitor','ports',
                 'Scans the ports of ' + host.ip + ' every ' + str(nemo.scan_period) + ' seconds and '
                 'shows the ports that open or close.'),
        MenuItem('Back',None,'Back to the list of hosts.'),
    ]
    info = lambda: [('address',host.ip,'cyan'),('hostname',host.hostname or '-','text'),
                    ('mac',Views.HostMac(host)[0],Views.HostMac(host)[1]),('vendor',Views.HostVendor(host)[0],Views.HostVendor(host)[1])]
    menu = MenuView(host.ip,items,'MONITOR ' + host.ip,side_info=info,side_title='HOST')
    while True:
        choice = app.Run(menu)
        if choice is None:
            return
        if choice == 'status':
            app.Run(Views.HostStatusView(nemo,host))
        elif choice == 'ports':
            app.Run(Views.HostPortsView(nemo,host))
