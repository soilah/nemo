## The terminal user interface of NeMo: a small curses framework with a dark neon
## (cyberpunk) theme.
##
## Everything is drawn by the main thread only: App.Run() redraws the current view about
## ten times per second and passes it the keys that are pressed. Scans run in other
## threads and only change the data that the views show (they never draw), so curses is
## never used by two threads at once.
##
## A view is an object with:
##   Title()                 -> text added to the breadcrumb of the header
##   Keys()                  -> [(key, label)] shown in the footer
##   Draw(canvas, y, x, h, w)   draws the view in the body of the screen
##   OnKey(key)              -> CONTINUE, or the result of the view (App.Run returns it)
##   Tick()                  -> CONTINUE, or the result (called before every redraw)

import contextlib
import curses
import textwrap
import time

import Engine
import Progress

CONTINUE = object()

KEY_ENTER = (10,13,curses.KEY_ENTER)
KEY_ESC = 27
KEY_BACKSPACE = (curses.KEY_BACKSPACE,127,8)
KEY_UP = (curses.KEY_UP,ord('k'))
KEY_DOWN = (curses.KEY_DOWN,ord('j'))

MIN_ROWS = 20
MIN_COLS = 70

LOGO = [
    '███╗   ██╗███████╗███╗   ███╗ ██████╗ ',
    '████╗  ██║██╔════╝████╗ ████║██╔═══██╗',
    '██╔██╗ ██║█████╗  ██╔████╔██║██║   ██║',
    '██║╚██╗██║██╔══╝  ██║╚██╔╝██║██║   ██║',
    '██║ ╚████║███████╗██║ ╚═╝ ██║╚██████╔╝',
    '╚═╝  ╚═══╝╚══════╝╚═╝     ╚═╝ ╚═════╝ ',
]
TAGLINE = 'NETWORK MONITOR  //  HOSTS · PORTS · SERVICES'


########## Theme ##########

BG = 233        #### the background of the screen (almost black)
BAR_BG = 235    #### the background of the header and footer bars

#### name: (foreground, background, bold) as xterm 256 color numbers
PALETTE = {
    'base': (252,BG,False),
    'text': (252,BG,False),
    'bright': (255,BG,True),
    'dim': (245,BG,False),
    'muted': (240,BG,False),
    'faint': (236,BG,False),
    'cyan': (51,BG,True),
    'cyan_dim': (37,BG,False),
    'magenta': (201,BG,True),
    'magenta_dim': (127,BG,False),
    'purple': (93,BG,False),
    'yellow': (226,BG,True),
    'amber': (214,BG,False),
    'green': (48,BG,True),
    'green_dim': (35,BG,False),
    'red': (197,BG,True),
    'red_dim': (161,BG,False),
    'blue': (39,BG,False),
    'border': (54,BG,False),
    'border_focus': (201,BG,False),
    'title': (51,BG,True),
    'title_dim': (37,BG,True),
    'sel': (BG,51,True),
    'sel_dim': (252,53,False),
    'key': (BG,201,True),
    'bar': (252,BAR_BG,False),
    'bar_dim': (244,BAR_BG,False),
    'bar_logo': (201,BAR_BG,True),
    'bar_cyan': (51,BAR_BG,True),
    'bar_purple': (93,BAR_BG,False),
    'badge_ok': (BG,48,True),
    'badge_bad': (255,161,True),
    'badge_warn': (BG,214,True),
    'badge_info': (BG,51,True),
    'badge_new': (BG,201,True),
    'badge_dim': (250,238,False),
    'input': (255,237,False),
    'cursor': (BG,51,False),
}
#### the colors of the progress bars (Progress.Render) are added as 'p_<style>'
for _name, (_color, _bold) in Progress.STYLES_256.items():
    PALETTE['p_'+_name] = (_color,BG,_bold)

#### colors of the gradient lines and of the logo (magenta to cyan)
GRADIENT = ['p_bar'+str(i) for i in range(Progress.BAR_GRADIENT_STEPS)]


def XtermRgb(n):
    if n < 16:
        basic = [(0,0,0),(205,0,0),(0,205,0),(205,205,0),(0,0,238),(205,0,205),(0,205,205),(229,229,229)]
        return basic[n % 8] if n < 8 else tuple(min(255,c+50) for c in basic[n % 8])
    if n < 232:
        n -= 16
        levels = [0,95,135,175,215,255]
        return (levels[n // 36],levels[(n // 6) % 6],levels[n % 6])
    gray = 8 + (n - 232)*10
    return (gray,gray,gray)


#### For terminals without 256 colors: the closest of the 8 basic colors.
#### Dark grays become black and light grays white.
def Basic8(n):
    r, g, b = XtermRgb(n)
    if max(r,g,b) - min(r,g,b) < 40:
        return curses.COLOR_BLACK if r < 128 else curses.COLOR_WHITE
    basic = {curses.COLOR_RED:(205,0,0),curses.COLOR_GREEN:(0,205,0),curses.COLOR_YELLOW:(205,205,0),
             curses.COLOR_BLUE:(0,0,238),curses.COLOR_MAGENTA:(205,0,205),curses.COLOR_CYAN:(0,205,205)}
    return min(basic,key=lambda c: sum((x-y)**2 for x, y in zip(basic[c],(r,g,b))))


class Theme:
    def __init__(self):
        self.attrs = dict()

    def Setup(self):
        curses.start_color()
        rich = curses.COLORS >= 256
        pair = 1
        for name, (fg, bg, bold) in PALETTE.items():
            if pair >= curses.COLOR_PAIRS:
                break
            if not rich:
                fg, bg = Basic8(fg), Basic8(bg)
                if fg == bg:
                    fg = curses.COLOR_WHITE if bg == curses.COLOR_BLACK else curses.COLOR_BLACK
            curses.init_pair(pair,fg,bg)
            self.attrs[name] = curses.color_pair(pair) | (curses.A_BOLD if bold else 0)
            pair += 1

    def __call__(self,name):
        return self.attrs.get(name,curses.A_NORMAL)


########## Drawing ##########

class Canvas:
    def __init__(self,window,theme):
        self.window = window
        self.theme = theme
        #### (top, bottom): rows outside are not drawn (used by scrolling areas)
        self.clip = None

    def Size(self):
        return self.window.getmaxyx()

    #### Writes text at y,x, cut to width (and to the screen). Returns the columns written.
    def Put(self,y,x,text,style='text',width=None):
        rows, cols = self.window.getmaxyx()
        if y < 0 or y >= rows or x >= cols or not text:
            return 0
        if self.clip is not None and not (self.clip[0] <= y < self.clip[1]):
            return 0
        if x < 0:
            text = text[-x:]
            x = 0
        limit = cols - x
        if width is not None:
            limit = min(limit,width)
        text = text[:max(0,limit)]
        if not text:
            return 0
        attr = style if isinstance(style,int) else self.theme(style)
        try:
            self.window.addstr(y,x,text,attr)
        except curses.error:
            #### writing the bottom right cell moves the cursor out of the screen; the text is written anyway
            pass
        return len(text)

    #### Writes [(text, style)] one after the other. Returns the x after the last one.
    def Segments(self,y,x,segments,width=None):
        end = None if width is None else x + width
        for text, style in segments:
            room = None if end is None else end - x
            if room is not None and room <= 0:
                break
            x += self.Put(y,x,text,style,room)
        return x

    def Fill(self,y,x,h,w,style='base',char=' '):
        for row in range(y,y+h):
            self.Put(row,x,char*w,style)

    def HLine(self,y,x,w,style='border',char='─'):
        self.Put(y,x,char*w,style)

    def VLine(self,y,x,h,style='border',char='│'):
        for row in range(y,y+h):
            self.Put(row,x,char,style)

    #### A neon line that goes from magenta to cyan
    def Gradient(self,y,x,w,char='━'):
        for col in range(w):
            self.Put(y,x+col,char,GRADIENT[col*len(GRADIENT)//max(1,w)])

    #### A box with an optional title on the top left and text on the top right.
    #### focus draws it with a heavy, bright border.
    def Box(self,y,x,h,w,title=None,focus=False,right=None,style=None,title_style=None):
        if h < 2 or w < 4:
            return
        style = style or ('border_focus' if focus else 'border')
        if focus:
            tl, tr, bl, br, hz, vt = '┏','┓','┗','┛','━','┃'
        else:
            tl, tr, bl, br, hz, vt = '┌','┐','└','┘','─','│'
        self.Put(y,x,tl + hz*(w-2) + tr,style)
        for row in range(y+1,y+h-1):
            self.Put(row,x,vt,style)
            self.Put(row,x+w-1,vt,style)
        self.Put(y+h-1,x,bl + hz*(w-2) + br,style)
        if title and len(title) + 2 > w - 6:
            #### too narrow for the decorations: the bare title, on the whole border
            self.Put(y,x+1,title,title_style or ('magenta' if focus else 'title'),w-2)
            title = ' ' + title + ' '
        elif title:
            title = ' ' + title + ' '
            self.Put(y,x+2,'▐',style)
            self.Put(y,x+3,title,title_style or ('magenta' if focus else 'title'),w-6)
            self.Put(y,x+3+min(len(title),w-6),'▌',style)
        if right:
            right = ' ' + right + ' '
            if len(right) < w - 6 - (len(title or '') + 2):
                self.Put(y,x+w-2-len(right),right,'dim')

    #### A small colored label like ' NEW '
    def Badge(self,y,x,text,style='badge_info'):
        return self.Put(y,x,' '+text+' ',style)

    #### A sparse grid of dots in the background, for empty areas
    def Backdrop(self,y,x,h,w):
        for row in range(y,y+h,2):
            line = ''.join('·' if (col + row) % 6 == 0 else ' ' for col in range(w))
            self.Put(row,x,line,'faint')


def Wrap(text,width):
    lines = []
    for paragraph in str(text).split('\n'):
        lines += textwrap.wrap(paragraph,max(1,width)) or ['']
    return lines


def FormatDuration(seconds):
    if seconds is None:
        return '--:--'
    return Progress.FormatDuration(max(0,seconds))


def FormatClock(timestamp):
    return time.strftime('%H:%M:%S',time.localtime(timestamp))


#### A progress or countdown bar: [(text, style)] that fits in width
def ProgressSegments(state,width):
    return [(text,'p_'+style) for text, style in Progress.Render(state,width)]


#### A bar for a value between 0 and 1, colored with the gradient
def MeterSegments(fraction,width,empty='░'):
    fraction = max(0.0,min(1.0,fraction))
    segments = []
    for cell in range(width):
        if cell < round(fraction*width):
            segments.append(('█',GRADIENT[cell*len(GRADIENT)//max(1,width)]))
        else:
            segments.append((empty,'p_bar_empty'))
    return segments


########## Text input ##########

class LineEdit:
    def __init__(self,text=''):
        self.text = str(text)
        self.cursor = len(self.text)

    #### Returns True if the key was used
    def OnKey(self,key):
        if key in KEY_BACKSPACE:
            if self.cursor > 0:
                self.text = self.text[:self.cursor-1] + self.text[self.cursor:]
                self.cursor -= 1
        elif key == curses.KEY_DC:
            self.text = self.text[:self.cursor] + self.text[self.cursor+1:]
        elif key == curses.KEY_LEFT:
            self.cursor = max(0,self.cursor-1)
        elif key == curses.KEY_RIGHT:
            self.cursor = min(len(self.text),self.cursor+1)
        elif key in (curses.KEY_HOME,1):
            self.cursor = 0
        elif key in (curses.KEY_END,5):
            self.cursor = len(self.text)
        elif 32 <= key < 127:
            self.text = self.text[:self.cursor] + chr(key) + self.text[self.cursor:]
            self.cursor += 1
        else:
            return False
        return True

    def Draw(self,canvas,y,x,w):
        start = max(0,self.cursor - w + 1)
        visible = self.text[start:start+w]
        canvas.Put(y,x,visible.ljust(w),'input')
        under = self.text[self.cursor] if self.cursor < len(self.text) else ' '
        canvas.Put(y,x+self.cursor-start,under,'cursor')


########## The application ##########

class App:
    def __init__(self,screen,nemo):
        self.screen = screen
        self.nemo = nemo
        self.theme = Theme()
        self.theme.Setup()
        self.canvas = Canvas(screen,self.theme)
        self.crumbs = []
        self.sections = []          #### names of the parts of the program we are in (breadcrumb)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        screen.keypad(True)
        screen.timeout(100)
        screen.bkgd(' ',self.theme('base'))

    #### with app.Section('Informer'): ... shows 'Informer' in the breadcrumb of the header
    @contextlib.contextmanager
    def Section(self,name):
        self.sections.append(name)
        try:
            yield
        finally:
            self.sections.pop()

    #### Shows view until it returns a result
    def Run(self,view):
        view.app = self
        self.crumbs.append(view)
        try:
            while True:
                result = view.Tick()
                if result is not CONTINUE:
                    return result
                self.Draw(view)
                key = self.screen.getch()
                if key == -1:
                    continue
                if key == curses.KEY_RESIZE:
                    self.screen.erase()
                    continue
                result = view.OnKey(key)
                if result is not CONTINUE:
                    return result
        finally:
            self.crumbs.pop()

    def Draw(self,view):
        canvas = self.canvas
        self.screen.erase()
        rows, cols = canvas.Size()
        if rows < MIN_ROWS or cols < MIN_COLS:
            message = 'Terminal too small: ' + str(cols) + 'x' + str(rows) + ' (needs ' + str(MIN_COLS) + 'x' + str(MIN_ROWS) + ')'
            canvas.Put(rows//2,max(0,(cols-len(message))//2),message,'amber')
            self.screen.refresh()
            return
        self.DrawHeader(rows,cols)
        self.DrawFooter(view,rows,cols)
        view.Draw(canvas,2,0,rows-3,cols)
        self.screen.refresh()

    def DrawHeader(self,rows,cols):
        canvas = self.canvas
        canvas.Put(0,0,' '*cols,'bar')
        x = canvas.Segments(0,0,[(' ◢◤ ','bar_logo'),('NEMO','bar_logo'),(' ▸ NETWORK MONITOR ','bar_dim')])
        names = []
        for name in self.sections + [view.Title() for view in self.crumbs]:
            if name and (not names or names[-1].upper() != name.upper()):
                names.append(name)
        for index, name in enumerate(names):
            style = 'bar_cyan' if index == len(names) - 1 else 'bar_dim'
            x = canvas.Segments(0,x,[('› ','bar_purple'),(name.upper()+' ',style)])

        #### right side: network, privileges, clock
        nemo = self.nemo
        right = []
        if nemo.network:
            right += [('NET ','bar_dim'),(str(nemo.network)+'  ','bar_cyan')]
        right += [(' ROOT ','badge_ok') if Engine.IsRoot() else (' USER ','badge_warn'),('  ','bar')]
        right += [(time.strftime('%H:%M:%S'),'bar'),(' ','bar')]
        width = sum(len(text) for text, style in right)
        if cols - width > x + 2:
            canvas.Segments(0,cols-width,right)
        canvas.Gradient(1,0,cols)

    def DrawFooter(self,view,rows,cols):
        canvas = self.canvas
        y = rows - 1
        canvas.Put(y,0,' '*cols,'bar')
        x = 1
        for key, label in view.Keys():
            needed = len(key) + len(label) + 4
            if x + needed > cols - 2:
                break
            x = canvas.Segments(y,x,[(' '+key+' ','key'),(' '+label+'  ','bar_dim')])
        status = view.Status()
        if status and x + len(status) + 2 < cols:
            canvas.Put(y,cols-len(status)-1,status,'bar_dim')

    #### Runs func(*args) in another thread while showing a progress panel.
    #### q stops it. Returns (stopped, result of func).
    def RunTask(self,title,message,func,*args):
        return self.Run(TaskView(title,message,func,args))


class View:
    app = None

    def Title(self):
        return ''

    def Keys(self):
        return []

    def Status(self):
        return ''

    def Draw(self,canvas,y,x,h,w):
        pass

    def OnKey(self,key):
        return CONTINUE

    def Tick(self):
        return CONTINUE


#### Settings of the session, shown in the side panels: [(name, value, style)]
def SessionInfo(nemo):
    stress = {1:'normal (1000)',2:'fast (100)',3:'full (65535)'}.get(nemo.port_stress,str(nemo.port_stress))
    return [
        ('network',str(nemo.network or '-'),'cyan'),
        ('scan type','version (-sV)' if nemo.scan_type == 2 else 'simple','text'),
        ('ports',str(nemo.ports_to_scan) if nemo.ports_to_scan else stress,'text'),
        ('scan period',str(nemo.scan_period)+' s','text'),
        ('mail alerts','on' if nemo.send_mail else 'off','green' if nemo.send_mail else 'muted'),
        ('privileges','root' if Engine.IsRoot() else 'user (no OS / UDP scans)','green' if Engine.IsRoot() else 'amber'),
    ]


def DrawKeyValues(canvas,y,x,w,pairs,key_width=13):
    for name, value, style in pairs:
        canvas.Put(y,x,name.upper().ljust(key_width),'muted')
        canvas.Put(y,x+key_width,str(value),style,w-key_width)
        y += 1
    return y


########## Menus ##########

class MenuItem:
    def __init__(self,label,value,description='',badge=None,badge_style='badge_dim'):
        self.label = label
        self.value = value
        self.description = description
        self.badge = badge
        self.badge_style = badge_style


#### A menu with a details panel for the highlighted item. Returns the value of the chosen
#### item, or None if q / ESC is pressed (or the item with the value None is chosen).
class MenuView(View):
    def __init__(self,title,items,heading=None,logo=False,side_info=None,back_label='back',side_title='SESSION'):
        self.title = title
        self.items = items
        self.heading = heading or title
        self.logo = logo
        self.side_info = side_info
        self.back_label = back_label
        self.side_title = side_title
        self.index = 0
        self.first = 0

    def Title(self):
        return self.title

    def Keys(self):
        return [('↑↓','select'),('ENTER','open'),('1-9','jump'),('Q',self.back_label)]

    def OnKey(self,key):
        if key in KEY_UP:
            self.index = (self.index - 1) % len(self.items)
        elif key in KEY_DOWN:
            self.index = (self.index + 1) % len(self.items)
        elif key in (curses.KEY_HOME,):
            self.index = 0
        elif key in (curses.KEY_END,):
            self.index = len(self.items) - 1
        elif ord('1') <= key <= ord('9') and key - ord('1') < len(self.items):
            self.index = key - ord('1')
            return self.items[self.index].value
        elif key in KEY_ENTER:
            return self.items[self.index].value
        elif key in (ord('q'),ord('Q'),KEY_ESC):
            return None
        return CONTINUE

    def Draw(self,canvas,y,x,h,w):
        canvas.Backdrop(y,x,h,w)
        total_w = min(w - 4,118)
        left = x + (w - total_w)//2
        has_side = total_w >= 80
        menu_w = min(44,max(30,total_w*2//5)) if has_side else total_w

        #### tall enough for the items, or for the details and the session info
        needed = len(self.items)*2 + 3
        if has_side:
            side_w = total_w - menu_w - 2
            longest = max(len(Wrap(item.description or '',side_w-6)) for item in self.items)
            needed = max(needed,longest + 4 + (len(self.side_info()) + 2 if self.side_info else 0))
        show_logo = self.logo and h >= needed + len(LOGO) + 4
        logo_h = len(LOGO) + 2 if show_logo else 0
        menu_h = min(h - 2 - logo_h,max(needed,12))
        top = y + max(1,(h - menu_h - logo_h)//2 - 1)
        if show_logo:
            logo_x = x + (w - len(LOGO[0]))//2
            for row, line in enumerate(LOGO):
                canvas.Put(top+row,logo_x,line,GRADIENT[min(len(GRADIENT)-1,row*2)])
            canvas.Put(top+len(LOGO),x + (w - len(TAGLINE))//2,TAGLINE,'dim')
            top += logo_h
        self.DrawMenu(canvas,top,left,menu_h,menu_w)
        if has_side:
            self.DrawSide(canvas,top,left+menu_w+2,menu_h,total_w-menu_w-2)

    def DrawMenu(self,canvas,y,x,h,w):
        canvas.Fill(y,x,h,w)
        canvas.Box(y,x,h,w,self.heading,focus=True)
        inner = h - 2
        spacing = 2 if len(self.items)*2 + 1 <= inner else 1
        visible = max(1,(inner - (1 if spacing == 2 else 0))//spacing)
        if self.index < self.first:
            self.first = self.index
        elif self.index >= self.first + visible:
            self.first = self.index - visible + 1
        row = y + 1 + (1 if spacing == 2 else 0)
        for index in range(self.first,min(len(self.items),self.first+visible)):
            item = self.items[index]
            selected = index == self.index
            style = 'sel' if selected else 'text'
            line = (' ▶ ' if selected else '   ') + '%02d  ' % (index+1) + item.label
            canvas.Put(row,x+2,line.ljust(w-4),style)
            if not selected:
                canvas.Put(row,x+5,'%02d' % (index+1),'magenta_dim')
            if item.badge:
                canvas.Badge(row,x+w-4-len(item.badge)-2,item.badge,item.badge_style)
            row += spacing
        if self.first > 0:
            canvas.Put(y,x+w-6,'▲','magenta')
        if self.first + visible < len(self.items):
            canvas.Put(y+h-1,x+w-6,'▼','magenta')

    def DrawSide(self,canvas,y,x,h,w):
        canvas.Fill(y,x,h,w)
        item = self.items[self.index]
        canvas.Box(y,x,h,w,item.label.upper())
        row = y + 2
        for line in Wrap(item.description or '',w-6):
            if row >= y + h - 2:
                break
            canvas.Put(row,x+3,line,'text')
            row += 1
        if self.side_info is not None:
            pairs = self.side_info()
            start = max(row + 1,y + h - len(pairs) - 2)
            if start + len(pairs) + 1 < y + h:
                canvas.Put(start,x+3,self.side_title,'title_dim')
                canvas.HLine(start,x+4+len(self.side_title),w-7-len(self.side_title),'faint','─')
                DrawKeyValues(canvas,start+1,x+3,w-6,pairs)


########## Tables ##########

class Column:
    def __init__(self,name,width=None,align='left'):
        self.name = name
        self.width = width      #### None: shares the room that is left
        self.align = align


#### A table to choose a row from. rows: [[(text, style), ...]], values: one per row.
#### Returns the value of the chosen row, None on q / ESC, or extra_keys[key] for those keys.
#### '/' filters the rows.
class TableView(View):
    def __init__(self,title,columns,rows,values,heading=None,extra_keys=None,empty='Nothing to show'):
        self.title = title
        self.heading = heading or title
        self.columns = columns
        self.rows = rows
        self.values = values
        self.extra_keys = extra_keys or dict()
        self.empty = empty
        self.index = 0
        self.first = 0
        self.filter = None          #### LineEdit while filtering
        self.filter_text = ''
        self.visible_rows = 10

    def Title(self):
        return self.title

    def Keys(self):
        if self.filter is not None:
            return [('ENTER','apply filter'),('ESC','clear filter')]
        keys = [('↑↓','select'),('ENTER','choose'),('/','filter')]
        keys += [(chr(key).upper(),label) for key, (value, label) in self.extra_keys.items()]
        return keys + [('Q','back')]

    def Shown(self):
        if not self.filter_text:
            return list(range(len(self.rows)))
        needle = self.filter_text.lower()
        return [i for i, row in enumerate(self.rows) if needle in ' '.join(text for text, style in row).lower()]

    def Status(self):
        shown = self.Shown()
        return str(min(self.index+1,len(shown))) + '/' + str(len(shown)) + (' (filtered)' if self.filter_text else '')

    def OnKey(self,key):
        if self.filter is not None:
            if key in KEY_ENTER:
                self.filter = None
            elif key == KEY_ESC:
                self.filter = None
                self.filter_text = ''
            elif self.filter.OnKey(key):
                self.filter_text = self.filter.text
                self.index = 0
            return CONTINUE

        shown = self.Shown()
        if key in KEY_UP:
            self.index = max(0,self.index - 1)
        elif key in KEY_DOWN:
            self.index = min(len(shown) - 1,self.index + 1)
        elif key == curses.KEY_PPAGE:
            self.index = max(0,self.index - self.visible_rows)
        elif key == curses.KEY_NPAGE:
            self.index = min(len(shown) - 1,self.index + self.visible_rows)
        elif key == curses.KEY_HOME:
            self.index = 0
        elif key == curses.KEY_END:
            self.index = len(shown) - 1
        elif key == ord('/'):
            self.filter = LineEdit(self.filter_text)
        elif key in KEY_ENTER and shown:
            return self.values[shown[self.index]]
        elif key in self.extra_keys:
            return self.extra_keys[key][0]
        elif key in (ord('q'),ord('Q'),KEY_ESC):
            return None
        self.index = max(0,self.index)
        return CONTINUE

    def Widths(self,w):
        fixed = sum(c.width for c in self.columns if c.width) + 2*(len(self.columns)-1)
        flexible = [c for c in self.columns if not c.width]
        share = max(6,(w - fixed)//max(1,len(flexible)))
        return [c.width or share for c in self.columns]

    def Draw(self,canvas,y,x,h,w):
        shown = self.Shown()
        canvas.Box(y,x+1,h,w-2,self.heading,focus=True,right=str(len(shown))+(' entry' if len(shown) == 1 else ' entries'))
        inner_x = x + 3
        inner_w = w - 6
        widths = self.Widths(inner_w)

        #### header
        col_x = inner_x
        for column, width in zip(self.columns,widths):
            name = column.name.upper()
            canvas.Put(y+1,col_x,name.rjust(width) if column.align == 'right' else name,'purple',width)
            col_x += width + 2
        canvas.HLine(y+2,inner_x,inner_w,'faint')

        bottom = y + h - 1 - (2 if self.filter is not None or self.filter_text else 0)
        self.visible_rows = max(1,bottom - (y + 3))
        if self.index < self.first:
            self.first = self.index
        elif self.index >= self.first + self.visible_rows:
            self.first = self.index - self.visible_rows + 1
        self.first = max(0,min(self.first,max(0,len(shown) - self.visible_rows)))

        if not shown:
            canvas.Put(y+4,inner_x,self.empty,'muted')
        for row_number, index in enumerate(shown[self.first:self.first+self.visible_rows]):
            row_y = y + 3 + row_number
            selected = self.first + row_number == self.index
            if selected:
                canvas.Put(row_y,inner_x-1,' '*(inner_w+2),'sel')
            col_x = inner_x
            for (text, style), column, width in zip(self.rows[index],self.columns,widths):
                text = str(text)
                if len(text) > width:
                    text = text[:max(0,width-1)] + '…'
                text = text.rjust(width) if column.align == 'right' else text
                canvas.Put(row_y,col_x,text,'sel' if selected else style,width)
                col_x += width + 2

        if len(shown) > self.visible_rows:
            #### scroll bar
            track = self.visible_rows
            thumb = max(1,track*self.visible_rows//len(shown))
            pos = (track - thumb)*self.first//max(1,len(shown) - self.visible_rows)
            for row in range(track):
                canvas.Put(y+3+row,x+w-3,'┃' if pos <= row < pos + thumb else '│','magenta' if pos <= row < pos + thumb else 'faint')

        if self.filter is not None or self.filter_text:
            canvas.HLine(y+h-3,inner_x,inner_w,'faint')
            canvas.Put(y+h-2,inner_x,'FILTER ','magenta')
            if self.filter is not None:
                self.filter.Draw(canvas,y+h-2,inner_x+7,min(40,inner_w-8))
            else:
                canvas.Put(y+h-2,inner_x+7,self.filter_text,'cyan')


########## Running a task ##########

#### Runs func(*args) in another thread and shows its progress. q stops it.
#### Returns (stopped, result).
class TaskView(View):
    def __init__(self,title,message,func,args):
        self.title = title
        self.message = message
        self.func = func
        self.args = args
        self.result = dict()
        self.thread = None
        self.started = time.time()

    def Title(self):
        return self.title

    def Keys(self):
        return [('Q','stop')]

    def Run(self):
        try:
            self.result['value'] = self.func(*self.args)
        except Exception as error:
            self.result['error'] = error

    def Tick(self):
        if self.thread is None:
            import threading
            self.thread = threading.Thread(target=self.Run,daemon=True)
            self.thread.start()
        if not self.thread.is_alive():
            if 'error' in self.result:
                raise self.result['error']
            return (False,self.result.get('value'))
        return CONTINUE

    def OnKey(self,key):
        if key in (ord('q'),ord('Q'),KEY_ESC):
            StopThread(self.app.nemo,self.thread)
            return (True,self.result.get('value'))
        return CONTINUE

    def Draw(self,canvas,y,x,h,w):
        canvas.Backdrop(y,x,h,w)
        box_w = min(w - 4,96)
        box_h = 9
        box_x = x + (w - box_w)//2
        box_y = y + max(1,(h - box_h)//2 - 2)
        canvas.Fill(box_y,box_x,box_h,box_w)
        canvas.Box(box_y,box_x,box_h,box_w,self.title.upper(),focus=True)
        canvas.Put(box_y+2,box_x+3,self.message,'bright',box_w-6)
        DrawProgressLine(canvas,box_y+4,box_x+3,box_w-6,self.app.nemo,waiting='waiting for nmap…',started=self.started)
        canvas.Put(box_y+6,box_x+3,'elapsed ' + FormatDuration(time.time()-self.started),'muted')
        hint = 'press Q to stop'
        canvas.Put(box_y+6,box_x+box_w-3-len(hint),hint,'muted')


#### Draws the progress of the running nmap scan, or a spinner with text when there is none
def DrawProgressLine(canvas,y,x,w,nemo,waiting='',started=None):
    state = nemo.progress_state
    if state is not None:
        canvas.Segments(y,x,ProgressSegments(state,w),w)
    else:
        spinner = Progress.SPINNER[int(time.time()*8) % len(Progress.SPINNER)]
        canvas.Segments(y,x,[(spinner+' ','p_spin'),(waiting,'dim')],w)


#### Stops a worker thread: tells the scans to stop, kills their nmap processes and waits
def StopThread(nemo,thread):
    if thread is None:
        return
    nemo.network_status.stopped.set()
    while thread.is_alive():
        nemo.proman.KillProcesses()
        thread.join(0.1)
    nemo.network_status.stopped.clear()
    nemo.progress_state = None


#### Asks a question with a box in the middle of the screen. Returns True for yes.
class ConfirmView(View):
    def __init__(self,title,message):
        self.title = title
        self.message = message

    def Keys(self):
        return [('Y','yes'),('N','no')]

    def OnKey(self,key):
        if key in (ord('y'),ord('Y')):
            return True
        if key in (ord('n'),ord('N'),ord('q'),ord('Q'),KEY_ESC):
            return False
        return CONTINUE

    def Draw(self,canvas,y,x,h,w):
        canvas.Backdrop(y,x,h,w)
        lines = Wrap(self.message,min(60,w-10))
        box_w = min(w - 4,max(len(line) for line in lines) + 8)
        box_h = len(lines) + 6
        box_x = x + (w - box_w)//2
        box_y = y + max(1,(h - box_h)//2)
        canvas.Fill(box_y,box_x,box_h,box_w)
        canvas.Box(box_y,box_x,box_h,box_w,self.title.upper(),focus=True)
        for row, line in enumerate(lines):
            canvas.Put(box_y+2+row,box_x+4,line,'text')
        canvas.Segments(box_y+box_h-2,box_x+4,[(' Y ','key'),(' yes   ','dim'),(' N ','key'),(' no','dim')])
