import asyncio
from asyncio.futures import Future
import logging
import ssl
from typing import Callable, Optional, Any, Dict, List

import websockets
from websockets.legacy.client import WebSocketClientProtocol, connect
from galaxy.api.jsonrpc import ApplicationError
from galaxy.api.errors import BackendNotAvailable, BackendTimeout, BackendError, InvalidCredentials, NetworkError, AccessDenied, AuthenticationRequired

from rsa import PublicKey, encrypt

from .authentication_cache import AuthenticationCache

from .websocket_list import WebSocketList
from .friends_cache import FriendsCache
from .games_cache import GamesCache
from .local_machine_cache import LocalMachineCache
from .protocol_client import ProtocolClient
from .stats_cache import StatsCache
from .times_cache import TimesCache
from .user_info_cache import UserInfoCache

from .enums import AuthCall, TwoFactorMethod, UserActionRequired, to_helpful_string, to_UserAction

from .steam_public_key import SteamPublicKey
from .steam_auth_polling_data import SteamPollingData

logger = logging.getLogger(__name__)
# do not log low level events from websockets
logging.getLogger("websockets").setLevel(logging.WARNING)


MAX_INCOMING_MESSAGE_SIZE = 2**24
RECONNECT_BASE_DELAY_SECONDS = 5
RECONNECT_MAX_DELAY_SECONDS = 300
STABLE_SESSION_SECONDS = 60
BLACKLISTED_CM_EXPIRATION_SEC = 300
AUTH_RESPONSE_TIMEOUT = 25
SESSION_READY_TIMEOUT = 45
FRIENDS_TIMEOUT = 30


def asyncio_future() -> Future:
    loop = asyncio.get_event_loop()
    return loop.create_future()


class WebSocketClient:
    def __init__(
        self,
        websocket_list: WebSocketList,
        ssl_context: ssl.SSLContext,
        friends_cache: FriendsCache,
        games_cache: GamesCache,
        translations_cache: Dict[int, Optional[Any]],
        stats_cache: StatsCache,
        times_cache: TimesCache,
        authentication_cache: AuthenticationCache,
        user_info_cache: UserInfoCache,
        local_machine_cache: LocalMachineCache,
        auth_lost_handler: Optional[Callable[[], None]] = None,
    ):
        self._ssl_context : ssl.SSLContext = ssl_context
        self._websocket: Optional[WebSocketClientProtocol] = None
        self._protocol_client: Optional[ProtocolClient] = None
        self._websocket_list : WebSocketList = websocket_list

        self._friends_cache : FriendsCache = friends_cache
        self._games_cache : GamesCache = games_cache
        self._translations_cache: Dict[int, Optional[Any]] = translations_cache
        self._stats_cache :StatsCache = stats_cache
        self._authentication_cache : AuthenticationCache = authentication_cache
        self._user_info_cache : UserInfoCache = user_info_cache
        self._local_machine_cache : LocalMachineCache = local_machine_cache
        self._times_cache : TimesCache = times_cache

        self.communication_queues : Dict[str, asyncio.Queue] = {'plugin': asyncio.Queue(), 'websocket': asyncio.Queue(),}
        self.used_server_cell_id: int = 0
        self._current_ws_address: Optional[str] = None

        self._steam_polling_data : Optional[SteamPollingData] = None

        self._notify_auth_lost = auth_lost_handler
        # The auth call being processed. It survives a reconnection, so it is retried on the next server.
        self._pending_auth_call: Optional[Dict[str, Any]] = None
        # True once a login succeeded: the session has to be restored after every reconnection.
        self._authenticated = False
        self._session_ready = asyncio.Event()
        self._wake_up = asyncio.Event()
        self._failures = 0

    def submit_auth_call(self, call: Dict[str, Any]):
        self.communication_queues['websocket'].put_nowait(call)
        self._wake_up.set()

    def abandon_auth_call(self, call_id: int):
        """The plugin stopped waiting for this call: do not retry it."""
        if self._pending_auth_call is not None and self._pending_auth_call.get('id') == call_id:
            self._pending_auth_call = None

    def _answer_auth_call(self, **answer):
        call, self._pending_auth_call = self._pending_auth_call, None
        if call is not None:
            self.communication_queues['plugin'].put_nowait({'id': call.get('id'), **answer})

    async def _back_off(self):
        """Wait before reconnecting: not at all the first time, then longer and longer."""
        self._failures += 1
        if self._failures == 1:
            return
        delay = min(RECONNECT_MAX_DELAY_SECONDS, RECONNECT_BASE_DELAY_SECONDS * 2 ** min(self._failures - 2, 10))
        logger.info("Reconnecting in %s seconds", delay)
        self._wake_up.clear()
        try:
            await asyncio.wait_for(self._wake_up.wait(), delay)  # a user action cuts the wait short
        except asyncio.TimeoutError:
            pass

    async def run(self, create_future_factory: Callable[[], Future]=asyncio_future):
        """Keep a connection to Steam for as long as there is a session, or an auth call to process.

        A lost connection is opened again and the session is restored with the refresh token.
        Only shutdown ends this loop: anything else would leave the plugin dead until Galaxy restarts.
        """
        loop = asyncio.get_running_loop()
        while True:
            if not self._authenticated and self._pending_auth_call is None:
                # Steam drops idle anonymous connections, so connect only when there is something to do.
                self._pending_auth_call = await self.communication_queues['websocket'].get()

            started = loop.time()
            try:
                await self._ensure_connected()
                started = loop.time()
                await self._run_session(create_future_factory())
                return  # the protocol client was closed: shutdown
            except asyncio.CancelledError as e:
                logger.warning(f"Websocket task cancelled {repr(e)}")
                raise
            except websockets.exceptions.ConnectionClosed as error:
                logger.warning("WebSocket disconnected (%s), reconnecting...", error)
            except (InvalidCredentials, AccessDenied, AuthenticationRequired) as error:
                logger.error(f"Authentication lost: {repr(error)}. The user has to log in again.")
                # Calls from Galaxy check the user info cache first; clearing it makes them report the lost authentication.
                self._authenticated = False
                self._user_info_cache.Clear()
                self._answer_auth_call(auth_result=UserActionRequired.InvalidAuthData)
                if self._notify_auth_lost is not None:
                    self._notify_auth_lost()
            except (BackendNotAvailable, BackendTimeout, BackendError, asyncio.TimeoutError) as error:
                logger.warning(f"{repr(error)}. Trying with different CM...")
                if self._current_ws_address is not None:
                    self._websocket_list.add_server_to_ignored(self._current_ws_address, timeout_sec=BLACKLISTED_CM_EXPIRATION_SEC)
            except Exception as error:
                logger.exception(f"Steam session failed: {repr(error)}")
            finally:
                self._session_ready.clear()

            await self._tear_down_connection()
            if loop.time() - started > STABLE_SESSION_SECONDS:
                self._failures = 0
            await self._back_off()

    async def _run_session(self, auth_lost: Future):
        run_task = asyncio.create_task(self._require_protocol_client().run())
        auth_task = asyncio.create_task(self._all_auth_calls(auth_lost))
        tasks = (run_task, auth_task, auth_lost)
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in (auth_lost, auth_task, run_task):  # the most specific reason first
                if task.done():
                    await task
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _tear_down_connection(self):
        try:
            await self._close_socket()
        except Exception:
            logger.exception("Error while closing websocket")
            self._websocket = None
        await self._close_protocol_client()
        # The answers to these requests are lost with the connection.
        self._stats_cache.abort_game_stats_import()
        self._times_cache.abort_game_times_import()

    async def _close_socket(self):
        if self._websocket is not None:
            logger.info("Closing websocket")
            await self._websocket.close()
            await self._websocket.wait_closed()
            self._websocket = None

    async def _close_protocol_client(self):
        is_socket_connected = True if self._websocket else False
        if self._protocol_client is not None:
            logger.info("Closing protocol client")
            await self._protocol_client.close(send_log_off=is_socket_connected)
            await self._protocol_client.wait_closed()
            self._protocol_client = None

    async def close(self):
        is_socket_connected = True if self._websocket else False
        if self._protocol_client is not None:
            await self._protocol_client.close(send_log_off=is_socket_connected)
        if self._websocket is not None:
            await self._websocket.close()

    async def wait_closed(self):
        if self._protocol_client is not None:
            await self._protocol_client.wait_closed()
        if self._websocket is not None:
            await self._websocket.wait_closed()

    def _require_protocol_client(self) -> ProtocolClient:
        if self._protocol_client is None:
            raise BackendNotAvailable("Steam protocol client is not connected")
        return self._protocol_client

    async def _require_session(self) -> ProtocolClient:
        """Return the protocol client once logged on, giving a reconnection some time to finish."""
        try:
            await asyncio.wait_for(self._session_ready.wait(), SESSION_READY_TIMEOUT)
        except asyncio.TimeoutError:
            raise BackendNotAvailable("Not logged on to Steam")
        return self._require_protocol_client()

    async def get_friends(self):
        await self._friends_cache.wait_ready(FRIENDS_TIMEOUT)
        return [str(user_id) for user_id in self._friends_cache.get_keys()]

    async def get_friends_nicknames(self):
        # Steam may not send any nickname list at all.
        await self._friends_cache.wait_nicknames_ready(FRIENDS_TIMEOUT)
        return self._friends_cache.get_nicknames()

    async def get_friends_info(self, users):
        await self._friends_cache.wait_ready(FRIENDS_TIMEOUT)
        result = {}
        for user_id in users:
            int_user_id = int(user_id)
            user_info = self._friends_cache.get(int_user_id)
            if user_info is not None:
                result[user_id] = user_info
        return result

    def _prioritize_game_stats_ids(self, game_ids: List[str]) -> List[str]:
        # Prioritize recently played titles to maximize useful progress before possible shutdown.
        unique_game_ids = list(dict.fromkeys(game_ids))

        def sort_key(game_id: str):
            cache_entry = self._times_cache.get(game_id, {})
            last_played = cache_entry.get("last_played") if isinstance(cache_entry, dict) else None
            if not isinstance(last_played, int):
                return (0, 0)
            return (1, last_played)

        return sorted(unique_game_ids, key=sort_key, reverse=True)

    async def refresh_game_stats(self, game_ids):
        protocol_client = await self._require_session()
        prioritized_game_ids = self._prioritize_game_stats_ids(game_ids)
        self._stats_cache.start_game_stats_import(prioritized_game_ids)
        logger.info(
            "Queued stats import for %d game(s) (requested: %d)",
            len(prioritized_game_ids),
            len(game_ids),
        )
        await protocol_client.import_game_stats(prioritized_game_ids)

    async def refresh_game_times(self):
        protocol_client = await self._require_session()
        self._times_cache.start_game_times_import()
        await protocol_client.import_game_times()

    async def cancel_game_stats_import(self):
        if self._protocol_client is not None:
            await self._protocol_client.cancel_game_stats_import()

    async def retrieve_collections(self):
        return await (await self._require_session()).retrieve_collections()


    async def _ensure_connected(self):
        if self._protocol_client is not None:
            return # already connected

        self._current_ws_address = None
        async for ws_address in self._websocket_list.get(self.used_server_cell_id):
            try:
                self._websocket = await asyncio.wait_for(connect(ws_address, ssl=self._ssl_context, max_size=MAX_INCOMING_MESSAGE_SIZE), 5)
                self._protocol_client = ProtocolClient(self._websocket, self._friends_cache, self._games_cache, self._translations_cache, self._stats_cache, self._times_cache, self._authentication_cache, self._user_info_cache, self._local_machine_cache, self.used_server_cell_id)
                self._current_ws_address = ws_address
                logger.info(f'Connected to Steam on CM {ws_address} on cell_id {self.used_server_cell_id}. Sending Hello')
                await self._require_protocol_client().finish_handshake()
                return
            except (asyncio.TimeoutError, OSError, websockets.exceptions.InvalidURI, websockets.exceptions.InvalidHandshake):
                self._websocket_list.add_server_to_ignored(ws_address, timeout_sec=BLACKLISTED_CM_EXPIRATION_SEC)

        # Every server failed, so the problem is most likely our own network
        # (e.g. waking up from sleep). Do not hold it against the servers.
        self._websocket_list.clear_ignored()
        raise BackendNotAvailable("Failed to connect to any Steam server")

    async def _all_auth_calls(self, auth_lost_future):
        async def auth_lost_handler(error):
            logger.warning("WebSocket client authentication lost")
            if not auth_lost_future.done():
                auth_lost_future.set_exception(error)

        if self._authenticated and self._pending_auth_call is None:
            logger.info("Restoring Steam session after reconnection")
            async with asyncio.timeout(AUTH_RESPONSE_TIMEOUT):
                ret_code = await self._log_on_with_token(auth_lost_handler)
            if ret_code != UserActionRequired.NoActionRequired:
                raise AuthenticationRequired()
            self._session_ready.set()

        while True:
            if self._pending_auth_call is None:
                self._pending_auth_call = await self.communication_queues['websocket'].get()
            try:
                async with asyncio.timeout(AUTH_RESPONSE_TIMEOUT):
                    ret_code = await self._process_auth_call(self._pending_auth_call, auth_lost_handler)
            except (BackendNotAvailable, BackendTimeout, BackendError, NetworkError):
                raise  # retried on another server
            except ApplicationError as error:
                logger.warning(f"Steam rejected the auth call: {repr(error)}")
                self._answer_auth_call(error=error)
                continue

            logger.info(f"Response from auth {ret_code}")
            if ret_code == UserActionRequired.NoActionRequired:
                logger.info("Finished authentication")
                self._authenticated = True
                self._session_ready.set()
            self._answer_auth_call(auth_result=ret_code)

    async def _log_on_with_token(self, auth_lost_handler) -> UserActionRequired:
        username = self._user_info_cache.account_username
        steam_id = self._user_info_cache.steam_id
        refresh_token = self._user_info_cache.refresh_token
        if not username or not steam_id or not refresh_token:
            return UserActionRequired.InvalidAuthData
        return await self._require_protocol_client().finalize_login(
            username, steam_id, refresh_token, auth_lost_handler
        )

    async def _process_auth_call(self, response: Dict[str, Any], auth_lost_handler) -> UserActionRequired:
        #auth flow changes (version 1.0.4+): Now, instead of just using the client login call, we need to do a few more steps.
        #Each of these steps is represented by an AuthCall enum value, and the backend sends us this value along with what they want us to do.
        logger.info(f" Got {response.keys()} from queue")
        mode = response.get('mode', AuthCall.RSA_AND_LOGIN)
        if mode == AuthCall.TOKEN and self._session_ready.is_set():
            return UserActionRequired.NoActionRequired  # already logged on
        if (mode == AuthCall.RSA_AND_LOGIN):
            ret_code = UserActionRequired.InvalidAuthData

            username_value = response.get('username')
            password_value = response.get('password')
            username = username_value if isinstance(username_value, str) else None
            password = password_value if isinstance(password_value, str) else None

            if (username is not None and username and password is not None and password):
                logger.info("Retrieving a uniquely generated RSA public key from steam")
                protocol_client = self._require_protocol_client()
                (successful, key) = await protocol_client.get_rsa_public_key(username, auth_lost_handler)
                if successful and key is not None:
                    enciphered = encrypt(password.encode('utf-8',errors="ignore"), key.rsa_public_key)
                    logger.info(f'Authenticating with user credentials')
                    self._steam_polling_data = await protocol_client.authenticate_password(username, enciphered, key.timestamp, auth_lost_handler)
                    if (self._steam_polling_data is not None and self._steam_polling_data.has_valid_confirmation_method()):
                        
                        self._user_info_cache.account_username = username
                        self._authentication_cache.update_authentication_cache(self._steam_polling_data.allowed_confirmations, self._steam_polling_data.extended_error_message)

                        method, _ = self._authentication_cache.two_factor_allowed_methods[0]
                        ret_code = to_UserAction(method)

                    if (ret_code != UserActionRequired.InvalidAuthData):
                        logger.info("GOT THE LOGIN DONE! ON TO 2FA")
                    else:
                        logger.info("LOGIN FAILED :( But hey, at least you're here!")

        elif (mode == AuthCall.UPDATE_TWO_FACTOR):
            code = response.get('two-factor-code')
            method = response.get('two-factor-method')
            if (self._steam_polling_data is None or not self._steam_polling_data.has_valid_confirmation_method()
                    or not isinstance(code, str) or not isinstance(method, TwoFactorMethod)):
                ret_code = UserActionRequired.InvalidAuthData
            else:
                logger.info(f'Updating two-factor with provided ' + to_helpful_string(method))
                ret_code = await self._require_protocol_client().update_two_factor(
                    self._steam_polling_data.client_id, self._steam_polling_data.steam_id,
                    code, method, auth_lost_handler
                )
        elif (mode == AuthCall.POLL_TWO_FACTOR):
            is_confirm = bool(response.get('is-confirm', False))
            logger.info("Polling to see if the user has completed any steam-guard related stuff")
            if self._steam_polling_data is None:
                ret_code = UserActionRequired.InvalidAuthData
            else:
                (ret_code, new_client_id) = await self._require_protocol_client().check_auth_status(
                    self._steam_polling_data.client_id, self._steam_polling_data.request_id,
                    is_confirm, auth_lost_handler
                )
                if new_client_id:  # 0 means the current id is still valid
                    self._steam_polling_data.client_id = new_client_id
        elif (mode == AuthCall.TOKEN):
            logger.info("Finalizing Log in using the new auth refresh token and the classic login call")
            ret_code = await self._log_on_with_token(auth_lost_handler)
        else:
            ret_code = UserActionRequired.InvalidAuthData

        return ret_code
