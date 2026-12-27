"""Acts as Galaxy: launches the plugin with Galaxy's own Python and runner, real Steam directory, no login."""
import asyncio, json, os, sys, tempfile
G = r"C:\Program Files (x86)\GOG Galaxy"
async def main(plugin):
    log = os.path.join(tempfile.mkdtemp(), "p.log"); q = {}; notes = []; ready = asyncio.Event(); conn = {}
    async def on(r, w):
        conn["w"] = w; ready.set()
        while line := await r.readline():
            m = json.loads(line)
            if "id" in m and m["id"] in q: q[m["id"]].set_result(m)
            else: notes.append(m.get("method"))
    s = await asyncio.start_server(on, "127.0.0.1", 0, limit=2**24); port = s.sockets[0].getsockname()[1]
    p = await asyncio.create_subprocess_exec(G + r"\python\python.exe", G + r"\plugin_runner.py", os.path.join(plugin, "plugin.py"), "tok", str(port), log)
    n = 0
    async def call(method, **params):
        nonlocal n; n += 1; q[str(n)] = f = asyncio.get_running_loop().create_future()
        conn["w"].write((json.dumps({"jsonrpc": "2.0", "id": str(n), "method": method, "params": params}) + "\n").encode())
        return await asyncio.wait_for(f, 75)
    try:
        await asyncio.wait_for(ready.wait(), 15)
        print("capabilities", len((await call("get_capabilities"))["result"]["features"]), "features")
        print("cache", await call("initialize_cache", data={}))
        print("local", [(g["game_id"], g["local_game_state"]) for g in (await call("import_local_games"))["result"]["local_games"]])
        a = (await call("init_authentication"))["result"]; print("auth", list(a), str(a)[-160:])
        print("owned w/o login", (await call("import_owned_games")).get("error"))
        # A non-existent account proves the round trip to the real Steam servers without using anybody's credentials.
        if "--network" in sys.argv:
            r = await call("pass_login_credentials", step="", credentials={"end_uri": "x/login_finished?username=zz_no_such_user_probe&password=probe"}, cookies=[])
            print("real Steam answers:", str(r)[-230:])
        print("shutdown", (await call("shutdown")).get("result", "ok"))
        print("exit code", await asyncio.wait_for(p.wait(), 20), "notifications", notes)
    finally:
        if p.returncode is None: p.kill()
        t = open(log, encoding="utf-8").read(); bad = [l for l in t.splitlines() if " - ERROR - " in l or "Traceback" in l or " - WARNING - " in l]
        print("log problems:", *bad[:15], sep="\n  ")
asyncio.run(main(os.path.abspath(sys.argv[1])))
