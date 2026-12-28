"""Synthetic AppContainer desktop application. Never operate the user's desktop."""
import sys
import tempfile
import threading
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from workspace_ai.desktop_preview import run

APP="""import tkinter as tk
root=tk.Tk()
entry=tk.Entry(root)
entry.pack()
label=tk.Label(root,text='Ready')
label.pack()
def update():
    label.config(text='Hello '+entry.get())
    open('fixture.txt','w').write('inside')
tk.Button(root,text='Greet',command=update).pack()
root.mainloop()
"""

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as home:
        result=run(Path(home),{"app.py":APP},"app.py",
                   [{"type":"Ada","target":"entry-1"},{"click":"Greet"},{"screenshot":True}],threading.Event())
        assert "Hello Ada" in result["text"] and result["png"].startswith("iVBOR")
        assert not list(Path(home).iterdir())
        print("Isolated desktop input, capture and cleanup passed")
