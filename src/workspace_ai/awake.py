"""Keep Windows from sleeping while agents work. Changes no power setting and ends with the work."""
import ctypes as c
import threading

CONTINUOUS,SYSTEM=0x80000000,0x1
LOW_BATTERY=25


class Power(c.Structure):
    _fields_=[("line",c.c_ubyte),("flag",c.c_ubyte),("percent",c.c_ubyte),("saver",c.c_ubyte),("left",c.c_ulong),("full",c.c_ulong)]


def power():
    """(plugged in, battery percent). An unknown reading counts as plugged in."""
    status=Power()
    if not c.windll.kernel32.GetSystemPowerStatus(c.byref(status)):
        return True,100
    return status.line!=0,100 if status.percent>100 else status.percent


def hold(on):
    c.windll.kernel32.SetThreadExecutionState(c.c_uint(CONTINUOUS|SYSTEM if on else CONTINUOUS))


class Awake:
    """busy() says whether agents are working, idle() whether they only wait for the owner."""
    def __init__(self,busy,idle,*,seconds=15,power=power,hold=hold):
        self.busy,self.idle,self.seconds,self.power,self.hold=busy,idle,seconds,power,hold
        self.lock=threading.Lock()
        self.thread=None
        self.wake=threading.Event()

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.thread=threading.Thread(target=self.run,daemon=True)
            self.thread.start()

    def wanted(self):
        plugged,percent=self.power()
        return plugged or percent>LOW_BATTERY and not self.idle()

    def run(self):
        # The request belongs to this thread, so Windows drops it even if the program crashes.
        state=False
        try:
            while True:
                with self.lock:
                    if not self.busy():
                        self.thread=None
                        return
                now=self.wanted()
                if now!=state:
                    self.hold(now)
                    state=now
                self.wake.wait(self.seconds)
        finally:
            if state:
                self.hold(False)
