from __future__ import annotations

import unittest
import enum
import types
from pathlib import Path
import sys
from typing import Any
from unittest.mock import patch


PLUGIN_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_DIR))


class MessageType(enum.Enum):
    FRIEND_MESSAGE = "FriendMessage"
    GROUP_MESSAGE = "GroupMessage"
    OTHER_MESSAGE = "OtherMessage"


class FakeLogger:
    def info(self, *args: Any, **kwargs: Any) -> None:
        pass

    def warning(self, *args: Any, **kwargs: Any) -> None:
        pass


class FakeStar:
    def __init__(self, context: Any, config: dict | None = None) -> None:
        self.context = context


class FakeCommandGroup:
    def command(self, *args: Any, **kwargs: Any):
        return identity_decorator


class FakePermissionType:
    ADMIN = "admin"


class FakeEventMessageType:
    ALL = "all"


def identity_decorator(func):
    return func


def decorator_factory(*args: Any, **kwargs: Any):
    return identity_decorator


def command_group_factory(*args: Any, **kwargs: Any):
    def decorate(func):
        return FakeCommandGroup()

    return decorate


fake_filter = types.SimpleNamespace(
    on_llm_request=decorator_factory,
    event_message_type=decorator_factory,
    EventMessageType=FakeEventMessageType,
    regex=decorator_factory,
    command_group=command_group_factory,
    permission_type=decorator_factory,
    PermissionType=FakePermissionType,
)

sys.modules.setdefault("astrbot", types.ModuleType("astrbot"))
sys.modules.setdefault("astrbot.api", types.ModuleType("astrbot.api"))
sys.modules["astrbot.api"].logger = FakeLogger()

sys.modules.setdefault("astrbot.api.event", types.ModuleType("astrbot.api.event"))
sys.modules["astrbot.api.event"].AstrMessageEvent = object
sys.modules["astrbot.api.event"].filter = fake_filter

sys.modules.setdefault("astrbot.api.platform", types.ModuleType("astrbot.api.platform"))
sys.modules["astrbot.api.platform"].MessageType = MessageType

sys.modules.setdefault("astrbot.api.star", types.ModuleType("astrbot.api.star"))
sys.modules["astrbot.api.star"].Context = object
sys.modules["astrbot.api.star"].Star = FakeStar

sys.modules.setdefault("astrbot.core", types.ModuleType("astrbot.core"))
sys.modules.setdefault("astrbot.core.config", types.ModuleType("astrbot.core.config"))
sys.modules.setdefault(
    "astrbot.core.config.astrbot_config",
    types.ModuleType("astrbot.core.config.astrbot_config"),
)
sys.modules["astrbot.core.config.astrbot_config"].AstrBotConfig = dict

from main import AccessGatePlugin  # noqa: E402


class FakeBot:
    def __init__(self, *, friends: list[str], groups: dict[str, list[dict[str, Any]]]):
        self.friends = friends
        self.groups = groups

    async def call_action(self, action: str, **payload: Any) -> Any:
        if action == "get_friend_list":
            return [{"user_id": user_id} for user_id in self.friends]
        if action == "get_group_member_list":
            group_id = str(payload["group_id"])
            if group_id not in self.groups:
                raise RuntimeError("group not found")
            return self.groups[group_id]
        raise RuntimeError(f"unexpected action: {action}")


class FakeEvent:
    def __init__(
        self,
        *,
        message_type: MessageType,
        sender_id: str,
        group_id: str = "",
        platform_name: str = "aiocqhttp",
        platform_id: str = "default",
        session_id: str = "",
        bot: FakeBot | None = None,
        message: str = "hello",
        admin: bool = False,
        self_id: str = "bot",
    ):
        self._message_type = message_type
        self._sender_id = sender_id
        self._group_id = group_id
        self._platform_name = platform_name
        self._platform_id = platform_id
        self._session_id = session_id or group_id or sender_id
        self._message = message
        self._self_id = self_id
        self._extras: dict[str, Any] = {}
        self.role = "admin" if admin else "member"
        self.sent: list[str] = []
        self.stopped = False
        if bot is not None:
            self.bot = bot

    def get_platform_name(self) -> str:
        return self._platform_name

    def get_platform_id(self) -> str:
        return self._platform_id

    def get_message_type(self) -> MessageType:
        return self._message_type

    def get_sender_id(self) -> str:
        return self._sender_id

    def get_self_id(self) -> str:
        return self._self_id

    def get_group_id(self) -> str:
        return self._group_id

    def get_session_id(self) -> str:
        return self._session_id

    def get_message_str(self) -> str:
        return self._message

    def is_admin(self) -> bool:
        return self.role == "admin"

    def plain_result(self, text: str) -> str:
        return text

    async def send(self, message: str) -> None:
        self.sent.append(message)

    def get_extra(self, key: str | None = None, default: Any = None) -> Any:
        if key is None:
            return self._extras
        return self._extras.get(key, default)

    def set_extra(self, key: str, value: Any) -> None:
        self._extras[key] = value

    def stop_event(self) -> None:
        self.stopped = True


class AccessGateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = {
            "enabled": True,
            "user_whitelist_enabled": False,
            "user_whitelist_override_group_rules": False,
            "allowed_users": [],
            "allowed_groups": ["100"],
            "allowed_channels": [],
            "authorized_reviewer_groups": ["900"],
            "cache_ttl_seconds": 0,
            "block_reply_cooldown_seconds": 60,
            "private_block_reply": "blocked",
            "group_block_reply_enabled": False,
        }
        self.plugin = AccessGatePlugin(context=object(), config=self.config)

    async def test_private_cache_is_scoped_to_platform_and_bot(self):
        self.config["cache_ttl_seconds"] = 300
        params = dict(message_type=MessageType.FRIEND_MESSAGE, sender_id="2")
        first = FakeBot(friends=["2"], groups={"900": [{"user_id": "2"}]})
        allowed = FakeEvent(**params, platform_id="a", self_id="10", bot=first)
        await self.plugin.enforce_message_access(allowed)
        self.assertFalse(allowed.stopped)

        other_account = FakeEvent(
            **params, platform_id="a", self_id="11",
            bot=FakeBot(friends=[], groups=first.groups),
        )
        other_platform = FakeEvent(
            **params, platform_id="b", self_id="10",
            bot=FakeBot(friends=["2"], groups={"900": []}),
        )
        await self.plugin.on_llm_request(other_account, object())
        await self.plugin.enforce_message_access(other_platform)
        self.assertTrue(other_account.stopped)
        self.assertTrue(other_platform.stopped)

    async def test_missing_cache_identity_rechecks_membership(self):
        self.config["cache_ttl_seconds"] = 300
        for platform, account in (("", "10"), ("a", "")):
            with self.subTest(platform=platform, account=account):
                bot = FakeBot(friends=["2"], groups={"900": [{"user_id": "2"}]})
                event = FakeEvent(
                    message_type=MessageType.FRIEND_MESSAGE, sender_id="2",
                    platform_id=platform, self_id=account, bot=bot,
                )
                self.assertTrue((await self.plugin._check_access(event)).allowed)
                bot.groups["900"] = []
                self.assertFalse((await self.plugin._check_access(event)).allowed)

    async def test_cache_expiry_and_group_invalidation(self):
        self.config["cache_ttl_seconds"] = 300
        bot = FakeBot(friends=["2"], groups={"900": [{"user_id": "2"}]})
        event = FakeEvent(message_type=MessageType.FRIEND_MESSAGE, sender_id="2", bot=bot)
        with patch.object(bot, "call_action", wraps=bot.call_action) as call:
            with patch("main.time", monotonic=lambda: 100):
                self.assertTrue((await self.plugin._check_access(event)).allowed)
                self.assertTrue((await self.plugin._check_access(event)).allowed)
                self.assertEqual(call.await_count, 2)
                self.plugin._clear_group_cache("900")
                self.assertTrue((await self.plugin._check_access(event)).allowed)
                self.assertEqual(call.await_count, 3)
            with patch("main.time", monotonic=lambda: 401):
                self.assertTrue((await self.plugin._check_access(event)).allowed)
                self.assertEqual(call.await_count, 5)

    async def test_private_non_friend_is_blocked(self):
        event = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="2",
            bot=FakeBot(friends=["1"], groups={"900": [{"user_id": "2"}]}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertTrue(event.stopped)
        self.assertEqual(event.sent, ["blocked"])

    async def test_private_friend_not_in_reviewer_group_is_blocked(self):
        event = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="2",
            bot=FakeBot(
                friends=["2"],
                groups={
                    "100": [{"user_id": "2"}],
                    "900": [{"user_id": "3"}],
                },
            ),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertTrue(event.stopped)

    async def test_private_friend_in_reviewer_group_is_allowed(self):
        event = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="2",
            bot=FakeBot(friends=["2"], groups={"900": [{"user_id": "2"}]}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertFalse(event.stopped)

    async def test_group_not_allowed_is_blocked_silently(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="9",
            group_id="200",
            bot=FakeBot(friends=["1"], groups={"200": []}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertTrue(event.stopped)
        self.assertEqual(event.sent, [])

    async def test_allowed_group_is_allowed_without_admin_checks(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="9",
            group_id="100",
            bot=FakeBot(friends=[], groups={}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertFalse(event.stopped)

    async def test_group_whitelist_does_not_require_owner_or_admin_friend(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="9",
            group_id="100",
            bot=FakeBot(
                friends=[],
                groups={"100": [{"user_id": "2", "role": "member"}]},
            ),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertFalse(event.stopped)

    async def test_group_whitelist_ignores_group_member_api_errors(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="9",
            group_id="100",
            bot=FakeBot(friends=[], groups={}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertFalse(event.stopped)

    async def test_user_whitelist_mode_blocks_unlisted_user_in_allowed_group(self):
        self.config["user_whitelist_enabled"] = True
        self.config["allowed_users"] = ["8"]
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="9",
            group_id="100",
            bot=FakeBot(friends=[], groups={}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertTrue(event.stopped)

    async def test_user_whitelist_mode_allows_listed_user_in_allowed_group(self):
        self.config["user_whitelist_enabled"] = True
        self.config["allowed_users"] = ["9"]
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="9",
            group_id="100",
            bot=FakeBot(friends=[], groups={}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertFalse(event.stopped)

    async def test_user_whitelist_override_allows_listed_user_in_unlisted_group(self):
        self.config["user_whitelist_enabled"] = True
        self.config["user_whitelist_override_group_rules"] = True
        self.config["allowed_users"] = ["9"]
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="9",
            group_id="200",
            bot=FakeBot(friends=[], groups={}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertFalse(event.stopped)

    async def test_user_whitelist_mode_blocks_unlisted_private_user(self):
        self.config["user_whitelist_enabled"] = True
        self.config["allowed_users"] = ["3"]
        event = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="2",
            bot=FakeBot(friends=["2"], groups={"900": [{"user_id": "2"}]}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertTrue(event.stopped)

    async def test_user_whitelist_override_allows_friend_without_reviewer_group(self):
        self.config["user_whitelist_enabled"] = True
        self.config["user_whitelist_override_group_rules"] = True
        self.config["allowed_users"] = ["2"]
        event = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="2",
            bot=FakeBot(friends=["2"], groups={"900": [{"user_id": "3"}]}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertFalse(event.stopped)

    async def test_kook_channel_not_allowed_is_blocked(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="9",
            group_id="channel-1",
            session_id="channel-1",
            platform_name="kook",
            platform_id="kook-main",
        )

        await self.plugin.on_llm_request(event, object())

        self.assertTrue(event.stopped)

    async def test_kook_channel_allowed_by_channel_whitelist(self):
        self.config["allowed_channels"] = ["kook:kook-main:channel-1"]
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="9",
            group_id="channel-1",
            session_id="channel-1",
            platform_name="kook",
            platform_id="kook-main",
        )

        await self.plugin.on_llm_request(event, object())

        self.assertFalse(event.stopped)

    async def test_admin_gate_command_is_not_preflight_blocked(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="1",
            group_id="999",
            message="gate allow_group 999",
            admin=True,
        )

        await self.plugin.gate_command_preflight(event)

        self.assertFalse(event.stopped)

    async def test_allow_current_adds_qq_group_to_group_whitelist(self):
        self.config["allowed_groups"] = []
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="1",
            group_id="100",
            admin=True,
        )

        results = [result async for result in self.plugin.gate_allow_current(event)]

        self.assertIn("100", self.config["allowed_groups"])
        self.assertEqual(self.config["allowed_channels"], [])
        self.assertEqual(len(results), 1)

    async def test_allow_current_adds_non_qq_channel_to_channel_whitelist(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="1",
            group_id="channel-1",
            session_id="channel-1",
            platform_name="kook",
            platform_id="kook-main",
            admin=True,
        )

        results = [result async for result in self.plugin.gate_allow_current(event)]

        self.assertIn("kook:kook-main:channel-1", self.config["allowed_channels"])
        self.assertEqual(len(results), 1)

    async def test_deny_current_removes_non_qq_channel_from_channel_whitelist(self):
        self.config["allowed_channels"] = ["kook:kook-main:channel-1"]
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="1",
            group_id="channel-1",
            session_id="channel-1",
            platform_name="kook",
            platform_id="kook-main",
            admin=True,
        )

        results = [result async for result in self.plugin.gate_deny_current(event)]

        self.assertNotIn("kook:kook-main:channel-1", self.config["allowed_channels"])
        self.assertEqual(len(results), 1)

    async def test_user_whitelist_toggle_commands_update_config(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="1",
            group_id="999",
            admin=True,
        )

        enable_results = [
            result async for result in self.plugin.gate_enable_user_whitelist(event)
        ]
        override_results = [
            result async for result in self.plugin.gate_enable_user_override(event)
        ]
        disable_override_results = [
            result async for result in self.plugin.gate_disable_user_override(event)
        ]
        disable_results = [
            result async for result in self.plugin.gate_disable_user_whitelist(event)
        ]

        self.assertTrue(enable_results)
        self.assertTrue(override_results)
        self.assertTrue(disable_override_results)
        self.assertTrue(disable_results)
        self.assertFalse(self.config["user_whitelist_enabled"])
        self.assertFalse(self.config["user_whitelist_override_group_rules"])

    async def test_allow_user_command_updates_config(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="1",
            group_id="999",
            admin=True,
        )

        results = [result async for result in self.plugin.gate_allow_user(event, "9")]

        self.assertIn("9", self.config["allowed_users"])
        self.assertEqual(len(results), 1)

    async def test_deny_user_command_updates_config(self):
        self.config["allowed_users"] = ["9"]
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="1",
            group_id="999",
            admin=True,
        )

        results = [result async for result in self.plugin.gate_deny_user(event, "9")]

        self.assertNotIn("9", self.config["allowed_users"])
        self.assertEqual(len(results), 1)

    async def test_allow_current_user_uses_platform_scoped_key_for_non_qq(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="user-1",
            group_id="channel-1",
            session_id="channel-1",
            platform_name="kook",
            platform_id="kook-main",
            admin=True,
        )

        results = [result async for result in self.plugin.gate_allow_current_user(event)]

        self.assertIn("kook:kook-main:user-1", self.config["allowed_users"])
        self.assertEqual(len(results), 1)

    async def test_platform_scoped_user_whitelist_allows_non_qq_user(self):
        self.config["user_whitelist_enabled"] = True
        self.config["allowed_channels"] = ["kook:kook-main:channel-1"]
        self.config["allowed_users"] = ["kook:kook-main:user-1"]
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="user-1",
            group_id="channel-1",
            session_id="channel-1",
            platform_name="kook",
            platform_id="kook-main",
        )

        await self.plugin.on_llm_request(event, object())

        self.assertFalse(event.stopped)

    async def test_allow_reviewer_group_command_updates_config(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="1",
            group_id="999",
            admin=True,
        )

        results = [
            result
            async for result in self.plugin.gate_allow_reviewer_group(event, "901")
        ]

        self.assertIn("901", self.config["authorized_reviewer_groups"])
        self.assertEqual(len(results), 1)

    async def test_deny_reviewer_group_command_updates_config(self):
        event = FakeEvent(
            message_type=MessageType.GROUP_MESSAGE,
            sender_id="1",
            group_id="999",
            admin=True,
        )

        results = [
            result
            async for result in self.plugin.gate_deny_reviewer_group(event, "900")
        ]

        self.assertNotIn("900", self.config["authorized_reviewer_groups"])
        self.assertEqual(len(results), 1)

    async def test_api_error_is_blocked(self):
        event = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="2",
            bot=FakeBot(friends=["2"], groups={}),
        )

        await self.plugin.on_llm_request(event, object())

        self.assertTrue(event.stopped)

    async def test_duplicate_hooks_send_only_one_private_block_reply(self):
        event = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="2",
            bot=FakeBot(friends=["1"], groups={"900": []}),
        )

        await self.plugin.enforce_message_access(event)
        await self.plugin.on_llm_request(event, object())

        self.assertTrue(event.stopped)
        self.assertEqual(event.sent, ["blocked"])

    async def test_private_block_reply_uses_session_cooldown(self):
        bot = FakeBot(friends=["1"], groups={"900": []})
        first = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="2",
            bot=bot,
        )
        second = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="2",
            bot=bot,
        )

        await self.plugin.on_llm_request(first, object())
        await self.plugin.on_llm_request(second, object())

        self.assertEqual(first.sent, ["blocked"])
        self.assertEqual(second.sent, [])

    async def test_self_message_is_stopped_silently(self):
        event = FakeEvent(
            message_type=MessageType.FRIEND_MESSAGE,
            sender_id="bot",
            self_id="bot",
            bot=FakeBot(friends=[], groups={}),
        )

        await self.plugin.enforce_message_access(event)

        self.assertTrue(event.stopped)
        self.assertEqual(event.sent, [])


if __name__ == "__main__":
    unittest.main()
