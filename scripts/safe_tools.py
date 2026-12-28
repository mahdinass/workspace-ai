"""Safe protocol smoke tests. No desktop input, screenshots or external navigation."""
import asyncio
from workspace_ai.tools import session, lease, HOME

async def check():
    for kind,name,args in (("desktop","ControlStatus",{}),("browser","browser_tabs",{"action":"list"})):
        with lease(HOME/(kind+".lock")):
            async with session(kind) as client:
                assert name in {t.name for t in (await client.list_tools()).tools}
                result=await client.call_tool(name,arguments=args)
                if result.is_error:
                    raise RuntimeError(kind+" failed")
                print(kind,"read-only smoke passed",flush=True)

if __name__=="__main__":
    asyncio.run(check())
