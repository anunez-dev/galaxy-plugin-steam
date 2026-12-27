"""Regression tests. Usage: py test_regressions.py <plugin_dir> [unittest args]"""
import asyncio, base64, gzip, json, logging, os, struct, sys, tempfile, unittest
from unittest import mock
from types import SimpleNamespace as NS

PLUGIN = os.path.abspath(sys.argv.pop(1))
sys.path[:0] = [PLUGIN, os.path.join(PLUGIN, "modules")]
logging.disable(logging.CRITICAL)

import plugin as plugin_mod
import client
import backend_steam_network as bsn
from galaxy.api.errors import *
from galaxy.api.types import NextStep, Authentication, LocalGameState
from persistent_cache_state import PersistentCacheState
from websockets.legacy.server import serve
from websockets.legacy.client import connect as ws_connect
from steam_network import websocket_client as wc, protocol_client as pc, presence, machine_id
from steam_network.games_cache import GamesCache, App
from steam_network.stats_cache import StatsCache
from steam_network.times_cache import TimesCache
from steam_network.friends_cache import FriendsCache
from steam_network.protocol import protobuf_client as pb
from steam_network.protocol.consts import EMsg, EResult
from steam_network.protocol.steam_types import ProtoUserInfo
from steam_network.protocol.messages.steammessages_base_pb2 import CMsgProtoBufHeader
from steam_network.protocol.messages.steammessages_clientserver_login_pb2 import *
from steam_network.protocol.messages.steammessages_clientserver_friends_pb2 import *
from steam_network.protocol.messages.steammessages_clientserver_appinfo_pb2 import *
from steam_network.protocol.messages.service_cloudconfigstore_pb2 import *
from steam_network.protocol.messages.steammessages_player_pb2 import *
from steam_network.protocol.messages.steammessages_auth_pb2 import *
from galaxy.api.types import Authentication  # shadowed above

SID = 0x0110000100000000 + 4242
MASK = 0x80000000

def packet(emsg, msg, **hdr):
    h = CMsgProtoBufHeader(**hdr).SerializeToString()
    return struct.pack("<2I", int(emsg) | MASK, len(h)) + h + msg.SerializeToString()

def quick(name, value, *mods):
    """Shorten a timeout constant wherever it exists."""
    return [mock.patch.object(m, name, value) for m in mods if hasattr(m, name)]


class FakeSteam:
    """Local CM server speaking the real framing."""
    def __init__(self):
        self.logon_results = []      # successive EResults, default OK
        self.logons = []
        self.sockets = []
        self.password_result = EResult.OK
        self.connections = 0
        self.answer_times = True
    async def start(self):
        self.server = await serve(self.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
    async def stop(self):
        self.server.close(); await self.server.wait_closed()
    async def handle(self, ws):
        self.connections += 1
        self.sockets.append(ws)
        try:
            async for data in ws:
                emsg = struct.unpack("<I", data[:4])[0] & ~MASK
                n = struct.unpack("<I", data[4:8])[0]
                h = CMsgProtoBufHeader(); h.ParseFromString(data[8:8+n]); body = data[8+n:]
                if emsg == EMsg.ClientLogon:
                    m = CMsgClientLogon(); m.ParseFromString(body); self.logons.append(m)
                    r = self.logon_results.pop(0) if self.logon_results else EResult.OK
                    resp = CMsgClientLogonResponse(eresult=int(r), heartbeat_seconds=30)
                    if r == EResult.OK: resp.client_supplied_steamid = SID
                    await ws.send(packet(EMsg.ClientLogOnResponse, resp, steamid=SID, client_sessionid=7))
                elif h.target_job_name.startswith("Authentication.GetPasswordRSA"):
                    resp = CAuthentication_GetPasswordRSAPublicKey_Response(publickey_mod="c"*255+"d", publickey_exp="010001", timestamp=1)
                    await ws.send(packet(EMsg.ServiceMethodResponse, resp, target_job_name=h.target_job_name, jobid_target=h.jobid_source, eresult=1))
                elif h.target_job_name.startswith("Authentication.BeginAuth"):
                    resp = CAuthentication_BeginAuthSessionViaCredentials_Response()
                    await ws.send(packet(EMsg.ServiceMethodResponse, resp, target_job_name=h.target_job_name, jobid_target=h.jobid_source, eresult=int(self.password_result)))
                elif h.target_job_name.startswith("Player.ClientGetLastPlayed") and self.answer_times:
                    resp = CPlayer_GetLastPlayedTimes_Response()
                    g = resp.games.add(); g.appid = 10; g.playtime_forever = 77; g.last_playtime = 1700000000
                    await ws.send(packet(EMsg.ServiceMethodResponse, resp, target_job_name=h.target_job_name, jobid_target=h.jobid_source, eresult=1))
        except Exception:
            pass

async def until(cond, timeout=5):
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.02)


class Base(unittest.IsolatedAsyncioTestCase):
    def patch(self, *patches):
        for p in patches:
            p.start(); self.addCleanup(p.stop)
    def make_backend(self, cache=None, **kw):
        self.stored = []; self.added = []; self.lost = []
        extra = {}
        import inspect
        if "auth_lost_handler" in inspect.signature(bsn.SteamNetworkBackend.__init__).parameters:
            extra["auth_lost_handler"] = lambda: self.lost.append(1)
        b = bsn.SteamNetworkBackend(mock.Mock(), None, PersistentCacheState(), {} if cache is None else cache,
                                    lambda *a: None, self.stored.append, self.added.append, **extra)
        return b


class EndToEnd(Base):
    async def asyncSetUp(self):
        self.steam = FakeSteam(); await self.steam.start()
        self.patch(
            mock.patch.object(wc, "connect", lambda addr, ssl=None, **k: ws_connect(addr, **k)),
            mock.patch.object(pc, "machine_id", lambda: b"m" * 32),
            *quick("RECONNECT_INTERVAL_SECONDS", 0.1, wc), *quick("BLACKLISTED_CM_EXPIRATION_SEC", 0, wc),
            *quick("RECONNECT_BASE_DELAY_SECONDS", 0.05, wc),
        )
        self.b = self.make_backend()
        port = self.steam.port
        async def servers(cell):
            return [f"ws://127.0.0.1:{port}/cmsocket/"]
        self.patch(mock.patch.object(self.b._websocket_client._websocket_list, "_fetch_new_list", servers))
        real = bsn.asyncio.wait_for
        async def capped(aw, t):  # 60 s plugin wait -> 4 s
            return await real(aw, None if t is None else min(t, 4))
        self.patch(mock.patch.object(bsn.asyncio, "wait_for", capped))
    async def asyncTearDown(self):
        try:
            async with asyncio.timeout(5): await self.b.shutdown()
        except Exception: pass
        await self.steam.stop()
    def creds(self):
        e = lambda s: base64.b64encode(s.encode()).decode()
        return {"steam_id": e(str(SID)), "refresh_token": e("tok"), "account_username": e("u"), "persona_name": e("p")}

    async def test_stored_login(self):
        self.assertIsInstance(await self.b.authenticate(self.creds()), Authentication)

    async def test_relogin_after_connection_drop(self):
        await self.b.authenticate(self.creds())
        await self.steam.sockets[-1].close(1011)
        await until(lambda: len(self.steam.logons) >= 2)
        await self.b.prepare_game_times_context(["10"])
        self.assertEqual((await self.b.get_game_time("10", None)).time_played, 77)

    async def test_try_another_cm_is_retried_and_steam_id_kept(self):
        self.steam.logon_results = [EResult.TryAnotherCM]
        r = await self.b.authenticate(self.creds())
        self.assertIsInstance(r, Authentication); self.assertEqual(r.user_id, str(SID))
        self.assertEqual(self.steam.logons[-1].client_supplied_steam_id, SID)

    async def test_revoked_token_shows_login_page(self):
        self.steam.logon_results = [EResult.InvalidPassword]
        self.assertIsInstance(await self.b.authenticate(self.creds()), NextStep)

    async def test_rate_limit_is_reported_and_plugin_survives(self):
        await self.b.authenticate(None)
        self.steam.password_result = EResult.RateLimitExceeded
        c = {"end_uri": "file:///login_finished?username=u&password=p"}
        with self.assertRaises(TemporaryBlocked): await self.b.pass_login_credentials("", c, None)
        self.steam.password_result = EResult.InvalidPassword
        self.assertIsInstance(await self.b.pass_login_credentials("", c, None), NextStep)

    async def test_session_revoked_while_running_notifies_galaxy(self):
        await self.b.authenticate(self.creds())
        await self.steam.sockets[-1].send(packet(EMsg.ClientLoggedOff, CMsgClientLoggedOff(eresult=int(EResult.AccessDenied))))
        await until(lambda: self.lost)
        self.assertIsInstance(await self.b.authenticate(self.creds()), Authentication)  # still usable

    async def test_lost_reply_does_not_block_next_times_import(self):
        await self.b.authenticate(self.creds())
        self.steam.answer_times = False
        t = asyncio.create_task(self.b.prepare_game_times_context(["10"]))
        await until(lambda: self.b._times_cache.import_in_progress); await asyncio.sleep(0.2)
        self.steam.answer_times = True
        await self.steam.sockets[-1].close(1011)
        await asyncio.wait([t], timeout=3); self.assertTrue(t.done())
        t.exception()
        async with asyncio.timeout(3): await self.b.prepare_game_times_context(["10"])
        self.assertEqual((await self.b.get_game_time("10", None)).time_played, 77)

    async def test_approving_on_the_phone_after_a_first_early_check(self):
        c = self.b._websocket_client; c._steam_polling_data = NS(client_id=5, request_id=b"r")
        c._protocol_client = NS(check_auth_status=mock.AsyncMock(return_value=(wc.UserActionRequired.NoActionConfirmLogin, 0)))
        c.communication_queues["websocket"].put_nowait({"mode": wc.AuthCall.POLL_TWO_FACTOR, "is-confirm": True})
        t = asyncio.create_task(c._all_auth_calls(asyncio.get_running_loop().create_future())); await asyncio.sleep(0.1)
        t.cancel(); c._protocol_client = None
        self.assertEqual(c._steam_polling_data.client_id, 5)

    async def test_idle_login_window_does_not_reconnect_in_a_loop(self):
        await self.b.authenticate(None)
        await asyncio.sleep(0.2)
        for _ in range(3):
            if self.steam.sockets: await self.steam.sockets[-1].close(1000)
            await asyncio.sleep(0.15)
        self.assertLessEqual(self.steam.connections, 1)


class Protocol(Base):
    def proto(self):
        sock = mock.AsyncMock(); c = pb.ProtobufClient(sock); c.confirmed_steam_id = SID
        return c, sock
    async def feed(self, c, sock, *packets):
        """Run the real receive loop over the packets; it must survive all of them."""
        from websockets.exceptions import ConnectionClosedOK
        sock.recv.side_effect = [*packets, ConnectionClosedOK(None, None)]
        with self.assertRaises(ConnectionClosedOK): await c.run()

    async def test_receive_loop_survives_bad_packets(self):
        c, sock = self.proto(); seen = []
        async def info(uid, i): seen.append((uid, i.name))
        c.user_info_handler = info; c._session_id = 1
        m = CMsgClientPersonaState(); f = m.friends.add(); f.friendid = 5; f.persona_state = 99; f.player_name = "x"
        ok = CMsgClientPersonaState(); f = ok.friends.add(); f.friendid = 6; f.player_name = "y"
        for bad in (b"abc", packet(EMsg.ClientPersonaState, m), packet(EMsg.ClientAccountInfo, CMsgClientAccountInfo(), client_sessionid=9),
                    struct.pack("<2I", EMsg.ClientPersonaState | MASK, 0) + b"\xff\xff"):
            with self.subTest(bad=bad[:8]):
                seen.clear(); await self.feed(c, sock, bad, packet(EMsg.ClientPersonaState, ok))
                self.assertIn((6, "y"), seen)

    async def test_unknown_pics_ids_do_not_block_library(self):
        c, sock = self.proto(); g = GamesCache()
        p = pc.ProtocolClient.__new__(pc.ProtocolClient); p._games_cache = g
        c.app_info_handler = p._app_info_handler; c.package_info_handler = p._package_info_handler
        g.start_packages_import([NS(license=NS(package_id=i), shared=False) for i in (1, 2)])
        g.update_license_apps("1", "100"); g.update_packages("1")
        self.assertFalse(g.ready)
        r = CMsgClientPICSProductInfoResponse(); r.unknown_packageids.append(2); r.unknown_appids.append(100)
        await c._process_product_info_response(r.SerializeToString())
        self.assertTrue(g.ready)

    async def test_one_malformed_app_does_not_discard_the_rest(self):
        c, sock = self.proto(); g = GamesCache()
        p = pc.ProtocolClient.__new__(pc.ProtocolClient); p._games_cache = g
        c.app_info_handler = p._app_info_handler; c.package_info_handler = p._package_info_handler
        r = CMsgClientPICSProductInfoResponse()
        a = r.apps.add(); a.appid = 1; a.buffer = b'"appinfo"\n{\n "appid" "1"\n "common" {{{\0'
        a = r.apps.add(); a.appid = 2; a.buffer = b'"appinfo"\n{\n"appid" "2"\n"common"\n{\n"name" "Two"\n"type" "Game"\n}\n}\n\0'
        await c._process_product_info_response(r.SerializeToString())
        self.assertEqual(g._storing_map.apps["2"].title, "Two")

    async def test_localized_hidden_collection(self):
        c, _ = self.proto(); r = CCloudConfigStore_Download_Response(); d = r.data.add()
        for key, v in (("user-collections.hidden", {"id": "hidden", "name": "Ocultos", "added": [10]}),
                       ("user-collections.uc-1", {"id": "uc-1", "name": "RPG", "added": [10]}),
                       ("user-collections.uc-2", {"id": "uc-2", "name": "RPG", "added": [20]})):
            e = d.entries.add(); e.key = key; e.value = json.dumps(v)
        await c._process_collections_response(r.SerializeToString())
        ctx = c.collections["collections"]; b = self.make_backend()
        s = await b.get_game_library_settings("10", ctx)
        self.assertTrue(s.hidden); self.assertEqual(s.tags, ["RPG"])
        self.assertEqual((await b.get_game_library_settings("20", ctx)).tags, ["RPG"])

    async def test_collections_timeout(self):
        self.patch(*quick("COLLECTIONS_TIMEOUT", 0.1, pc))
        p = pc.ProtocolClient.__new__(pc.ProtocolClient); p._protobuf_client = self.proto()[0]
        with self.assertRaises(BackendTimeout):
            t = asyncio.create_task(p.retrieve_collections())
            done, _ = await asyncio.wait([t], timeout=1)
            if not done: t.cancel(); self.fail("hangs forever")
            await t


class Caches(Base):
    async def test_friends_without_avatar_or_nicknames(self):
        self.patch(*quick("FRIENDS_TIMEOUT", 0.1, wc))
        b = self.make_backend(); b._user_info_cache._steam_id = SID
        b._friends_cache.reset([5]); await b._friends_cache.update(5, ProtoUserInfo(name="Ana", state=1))
        t = asyncio.create_task(b.get_friends()); done, _ = await asyncio.wait([t], timeout=1)
        if not done: t.cancel(); self.fail("hangs forever")
        self.assertEqual([f.user_name for f in t.result()], ["Ana"])

    async def test_corrupted_games_cache(self):
        self.make_backend({"games": "{broken"})

    async def test_shutdown_without_login(self):
        await self.make_backend().shutdown()

    async def test_only_owned_games_are_announced(self):
        b = self.make_backend(); g = b._games_cache; g.add_game_lever = True
        g.start_packages_import([NS(license=NS(package_id=1), shared=False), NS(license=NS(package_id=2), shared=True)])
        g.update_license_apps("1", "12240"); g.update_license_apps("2", "20")
        for i in ("12240", "20", "30"): g.update_app_title(i, "T" + i, "game", None)
        await b._update_owned_games()
        self.assertEqual([x.game_id for x in self.added], ["12110"])

    async def test_partial_credentials_are_not_stored(self):
        b = self.make_backend(); u = b._user_info_cache
        self.patch(mock.patch("steam_network.secure_credential_storage.machine_id_v3", lambda: b"k"))
        for k, v in dict(steam_id=1, account_username="u", persona_name="p", refresh_token="t").items(): setattr(u, k, v)
        b.tick(); u.Clear(); u.steam_id = 2; b.tick()
        self.assertNotIn({}, self.stored); self.assertEqual(len(self.stored), 1)

    async def test_presence_token_with_regex_characters(self):
        info = ProtoUserInfo(state=1, game_id=1, rich_presence={"steam_display": "#S(1"})
        r = await presence.presence_from_user_info(info, {1: NS(tokens=[NS(name="#S(1", value=r"C:\d ok")])})
        self.assertEqual(r.in_game_status, r"C:\d ok")


class Plugin(Base):
    async def test_shutdown_steam_from_default_folder(self):
        d = os.path.join(tempfile.mkdtemp(), "Program Files (x86)"); os.mkdir(d); exe = os.path.join(d, "steam.exe"); open(exe, "w").close()
        self.assertTrue(plugin_mod._is_safe_executable_path(exe))
        self.assertFalse(plugin_mod._is_safe_executable_path("steam.exe"))

    async def test_cache_push_cooldown(self):
        p = plugin_mod.SteamPlugin(mock.Mock(), mock.Mock(), "t"); p.push_cache = mock.Mock()
        p._SteamPlugin__backend = mock.Mock(tick=lambda: None, shutdown=mock.AsyncMock())
        await asyncio.sleep(0.01)
        for _ in range(3):
            p._persistent_storage_state.modified = True; p.tick(); await asyncio.sleep(0.01)
        self.assertEqual(p.push_cache.call_count, 1); await p.shutdown()

    async def test_installed_game_missing_from_registry(self):
        d = tempfile.mkdtemp()
        for i, f in (("10", 4), ("11", 1026), ("228980", 4)):
            with open(os.path.join(d, f"appmanifest_{i}.acf"), "w") as h: h.write(f'"AppState"\n{{\n"appid" "{i}"\n"StateFlags" "{f}"\n}}\n')
        with mock.patch.object(client, "get_library_folders", lambda: [d]), mock.patch.object(client, "registry_apps_as_dict", dict):
            self.assertEqual([(g.game_id, g.local_game_state) for g in client.local_games_list()], [("10", LocalGameState.Installed)])

    async def test_uuid_lookup_opens_no_console(self):
        with mock.patch.object(machine_id.subprocess, "run", return_value=NS(returncode=0, stdout="UUID=1", stderr="")) as run:
            machine_id._system_id_cache = None; machine_id.machine_id_v3(); machine_id._system_id_cache = None
        self.assertTrue(all(c.kwargs.get("creationflags") == 0x08000000 for c in run.call_args_list))

if __name__ == "__main__":
    unittest.main()
