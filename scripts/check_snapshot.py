"""Offline Playwright MCP fixture. No external page or desktop access."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from workspace_ai import observations


if __name__=="__main__":
    with patch.object(observations,"fetch",return_value="<h1>Offline observation fixture</h1>"):
        text=asyncio.run(observations.read("browser","https://docs.example.org/",lambda:None))
        assert "Offline observation fixture" in text, "Missing isolated snapshot"
        print("Offline Playwright MCP snapshot passed")
    from workspace_ai import browser_preview
    def page(url,gate,doc,*,query="",limit=0):
        doc.feed('<a href="guide">Guide</a>' if url.endswith("/") else
                 '<input type="search" placeholder="Search"><details><summary>Expand</summary><p>Details here</p></details>')
        doc.close()
        return "".join(doc.parts)
    with patch.object(browser_preview,"fetch",page):
        result=asyncio.run(browser_preview.browse(browser_preview.Browser("https://docs.example.org/"),
            [{"click":"Guide"},{"target":"entry-1","type":"Offline"},{"click":"Expand"},{"screenshot":True}],lambda:None))
        assert result["png"].startswith("iVBOR") and "Offline" in result["text"] and "Details here" in result["text"]
        print("Isolated navigation, typing, click and screenshot passed")
