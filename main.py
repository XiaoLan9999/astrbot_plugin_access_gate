from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.platform import MessageType
from astrbot.api.star import Context, Star
from astrbot.core.config.astrbot_config import AstrBotConfig


BLOCK_REPLY_SENT_EXTRA = "access_gate_block_reply_sent"
DEFAULT_BLOCK_REPLY_COOLDOWN_SECONDS = 60
DEFAULT_PRIVATE_BLOCK_REPLY = (
    "你还没有通过机器人使用门禁。请先添加机器人好友，并加入已审核通过的群。"
)
DEFAULT_GROUP_BLOCK_REPLY = "该群还没有通过机器人门禁审核，已阻止 Agent 调用。"


class GateCheckError(RuntimeError):
    """Raised when platform data cannot be read safely."""


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str = "ok"


class AccessGatePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        self.config = config or {}
        self._friend_cache: dict[tuple[str, str], tuple[float, set[str]]] = {}
        self._group_member_cache: dict[tuple[str, str, str], tuple[float, list[dict[str, Any]]]] = {}
        self._block_reply_cooldowns: dict[str, float] = {}

    def _enabled(self) -> bool:
        return bool(self.config.get("enabled", True))

    def _user_whitelist_enabled(self) -> bool:
        return bool(self.config.get("user_whitelist_enabled", False))

    def _user_whitelist_override_group_rules(self) -> bool:
        return bool(self.config.get("user_whitelist_override_group_rules", False))

    def _cache_ttl(self) -> int:
        try:
            return max(0, int(self.config.get("cache_ttl_seconds", 300)))
        except (TypeError, ValueError):
            return 300

    def _block_reply_cooldown_seconds(self) -> int:
        try:
            return max(
                0,
                int(
                    self.config.get(
                        "block_reply_cooldown_seconds",
                        DEFAULT_BLOCK_REPLY_COOLDOWN_SECONDS,
                    )
                ),
            )
        except (TypeError, ValueError):
            return DEFAULT_BLOCK_REPLY_COOLDOWN_SECONDS

    def _config_list(self, key: str) -> list[str]:
        value = self.config.get(key, [])
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    def _allowed_groups(self) -> set[str]:
        return set(self._config_list("allowed_groups"))

    def _allowed_channels(self) -> set[str]:
        return set(self._config_list("allowed_channels"))

    def _allowed_users(self) -> set[str]:
        return set(self._config_list("allowed_users"))

    def _authorized_reviewer_groups(self) -> set[str]:
        return set(self._config_list("authorized_reviewer_groups"))

    @staticmethod
    def _sort_ids(values: set[str]) -> list[str]:
        def sort_key(value: str) -> tuple[int, int | str]:
            return (0, int(value)) if value.isdigit() else (1, value)

        return sorted(values, key=sort_key)

    def _save_config(self) -> None:
        save_config = getattr(self.config, "save_config", None)
        if callable(save_config):
            save_config()

    def _set_config_list(self, key: str, values: set[str]) -> None:
        self.config[key] = self._sort_ids(values)
        self._save_config()

    def _set_config_bool(self, key: str, value: bool) -> None:
        self.config[key] = bool(value)
        self._save_config()

    def _clear_group_cache(self, group_id: str | None = None) -> None:
        if group_id is None:
            self._group_member_cache.clear()
        else:
            for key in list(self._group_member_cache):
                if key[2] == str(group_id):
                    self._group_member_cache.pop(key)

    def _clear_all_cache(self) -> None:
        self._friend_cache.clear()
        self._group_member_cache.clear()

    @staticmethod
    def _normalize_action_result(result: Any) -> Any:
        if isinstance(result, dict) and "data" in result:
            return result["data"]
        return result

    @staticmethod
    def _normalize_user_id(value: Any) -> str:
        return str(value).strip()

    @staticmethod
    def _normalize_config_part(value: Any) -> str:
        text = str(value or "").strip()
        return text.replace("\\", "\\\\").replace(":", "\\:")

    @staticmethod
    def _safe_get_platform_id(event: AstrMessageEvent) -> str:
        get_platform_id = getattr(event, "get_platform_id", None)
        if not callable(get_platform_id):
            return ""
        try:
            return str(get_platform_id() or "").strip()
        except Exception:
            return ""

    @staticmethod
    def _safe_get_session_id(event: AstrMessageEvent) -> str:
        get_session_id = getattr(event, "get_session_id", None)
        if not callable(get_session_id):
            return ""
        try:
            return str(get_session_id() or "").strip()
        except Exception:
            return ""

    def _current_channel_id(self, event: AstrMessageEvent) -> str:
        return str(event.get_group_id() or "").strip() or self._safe_get_session_id(event)

    def _channel_key(self, event: AstrMessageEvent) -> str:
        platform_name = self._normalize_config_part(event.get_platform_name() or "unknown")
        platform_id = self._normalize_config_part(self._safe_get_platform_id(event))
        channel_id = self._normalize_config_part(self._current_channel_id(event))
        return f"{platform_name}:{platform_id}:{channel_id}"

    def _sender_key(self, event: AstrMessageEvent) -> str:
        platform_name = self._normalize_config_part(event.get_platform_name() or "unknown")
        platform_id = self._normalize_config_part(self._safe_get_platform_id(event))
        sender_id = self._normalize_config_part(event.get_sender_id() or "")
        return f"{platform_name}:{platform_id}:{sender_id}"

    def _user_in_user_whitelist(self, event: AstrMessageEvent) -> bool:
        sender_id = str(event.get_sender_id() or "").strip()
        if not sender_id:
            return False

        allowed_users = self._allowed_users()
        return sender_id in allowed_users or self._sender_key(event) in allowed_users

    def _block_reply_cooldown_key(self, event: AstrMessageEvent) -> str:
        message_type = getattr(event.get_message_type(), "value", event.get_message_type())
        conversation_id = (
            self._current_channel_id(event) or str(event.get_sender_id() or "").strip()
        )
        platform_name = self._normalize_config_part(event.get_platform_name() or "unknown")
        platform_id = self._normalize_config_part(self._safe_get_platform_id(event))
        conversation_id = self._normalize_config_part(conversation_id)
        return f"{platform_name}:{platform_id}:{message_type}:{conversation_id}"

    @staticmethod
    def _is_gate_command(event: AstrMessageEvent) -> bool:
        message = event.get_message_str().strip()
        if message.startswith("/"):
            message = message[1:].lstrip()
        return message == "gate" or message.startswith("gate ")

    @staticmethod
    def _is_aiocqhttp_platform(event: AstrMessageEvent) -> bool:
        return event.get_platform_name() == "aiocqhttp"

    @staticmethod
    def _is_aiocqhttp_event(event: AstrMessageEvent) -> bool:
        return AccessGatePlugin._is_aiocqhttp_platform(event) and hasattr(event, "bot")

    @staticmethod
    def _is_self_message(event: AstrMessageEvent) -> bool:
        try:
            sender_id = str(event.get_sender_id() or "").strip()
            self_id = str(event.get_self_id() or "").strip()
        except Exception:
            return False
        return bool(sender_id and self_id and sender_id == self_id)

    @staticmethod
    def _get_event_extra(event: AstrMessageEvent, key: str, default: Any = None) -> Any:
        get_extra = getattr(event, "get_extra", None)
        if not callable(get_extra):
            return default
        try:
            return get_extra(key, default)
        except TypeError:
            try:
                extra = get_extra(default={})
            except TypeError:
                extra = get_extra()
            return extra.get(key, default) if isinstance(extra, dict) else default

    @staticmethod
    def _set_event_extra(event: AstrMessageEvent, key: str, value: Any) -> None:
        set_extra = getattr(event, "set_extra", None)
        if callable(set_extra):
            set_extra(key, value)

    async def _call_onebot(
        self,
        event: AstrMessageEvent,
        action: str,
        **payload: Any,
    ) -> Any:
        bot = getattr(event, "bot", None)
        if bot is None:
            raise GateCheckError("missing_onebot_client")
        try:
            return self._normalize_action_result(
                await bot.call_action(action=action, **payload)
            )
        except Exception as exc:
            raise GateCheckError(f"onebot_api_failed:{action}:{exc}") from exc

    def _cache_valid(self, cached_at: float) -> bool:
        ttl = self._cache_ttl()
        return ttl > 0 and time.monotonic() - cached_at <= ttl

    def _onebot_cache_scope(self, event: AstrMessageEvent) -> tuple[str, str] | None:
        if not self._cache_ttl():
            return None
        platform_id = self._safe_get_platform_id(event)
        try:
            self_id = str(event.get_self_id() or "").strip()
        except Exception:
            return None
        if not platform_id or not self_id:
            return None
        return platform_id, self_id

    async def _friend_ids(self, event: AstrMessageEvent) -> set[str]:
        scope = self._onebot_cache_scope(event)
        cached = self._friend_cache.get(scope) if scope else None
        if cached and self._cache_valid(cached[0]):
            return cached[1]

        friends = await self._call_onebot(event, "get_friend_list")
        if not isinstance(friends, list):
            raise GateCheckError("invalid_friend_list")

        friend_ids = {
            self._normalize_user_id(friend.get("user_id"))
            for friend in friends
            if isinstance(friend, dict) and friend.get("user_id") is not None
        }
        if scope:
            self._friend_cache[scope] = (time.monotonic(), friend_ids)
        return friend_ids

    async def _group_members(
        self,
        event: AstrMessageEvent,
        group_id: str,
    ) -> list[dict[str, Any]]:
        group_id = str(group_id).strip()
        scope = self._onebot_cache_scope(event)
        key = (*scope, group_id) if scope else None
        cached = self._group_member_cache.get(key) if key else None
        if cached and self._cache_valid(cached[0]):
            return cached[1]

        query_group_id: int | str = int(group_id) if group_id.isdigit() else group_id
        members = await self._call_onebot(
            event,
            "get_group_member_list",
            group_id=query_group_id,
        )
        if not isinstance(members, list):
            raise GateCheckError(f"invalid_group_member_list:{group_id}")

        normalized = [member for member in members if isinstance(member, dict)]
        if key:
            self._group_member_cache[key] = (time.monotonic(), normalized)
        return normalized

    async def _is_user_friend(self, event: AstrMessageEvent, user_id: str) -> bool:
        return str(user_id) in await self._friend_ids(event)

    async def _user_in_any_reviewer_group(
        self,
        event: AstrMessageEvent,
        user_id: str,
    ) -> bool:
        private_groups = self._authorized_reviewer_groups()
        if not private_groups:
            return False

        user_id = str(user_id)
        for group_id in private_groups:
            members = await self._group_members(event, group_id)
            if any(self._normalize_user_id(m.get("user_id")) == user_id for m in members):
                return True
        return False

    async def _check_access(self, event: AstrMessageEvent) -> GateDecision:
        if not self._enabled():
            return GateDecision(True)

        user_whitelist_enabled = self._user_whitelist_enabled()
        user_rule_overrides = (
            user_whitelist_enabled and self._user_whitelist_override_group_rules()
        )
        user_whitelisted = self._user_in_user_whitelist(event)

        message_type = event.get_message_type()
        if message_type == MessageType.FRIEND_MESSAGE:
            if not self._is_aiocqhttp_event(event):
                return GateDecision(False, "unsupported_private_platform")
            user_id = event.get_sender_id()
            if not user_id:
                return GateDecision(False, "missing_user_id")
            if not await self._is_user_friend(event, user_id):
                return GateDecision(False, "private_user_is_not_friend")
            if user_rule_overrides and user_whitelisted:
                return GateDecision(True)
            if not await self._user_in_any_reviewer_group(event, user_id):
                return GateDecision(False, "private_user_is_not_in_reviewer_group")
            if user_whitelist_enabled and not user_whitelisted:
                return GateDecision(False, "user_is_not_allowed")
            return GateDecision(True)

        if message_type == MessageType.GROUP_MESSAGE:
            group_id = event.get_group_id()
            channel_key = self._channel_key(event)
            if user_rule_overrides and user_whitelisted:
                return GateDecision(True)
            if self._is_aiocqhttp_platform(event) and group_id in self._allowed_groups():
                if user_whitelist_enabled and not user_whitelisted:
                    return GateDecision(False, "user_is_not_allowed")
                return GateDecision(True)
            if channel_key in self._allowed_channels():
                if user_whitelist_enabled and not user_whitelisted:
                    return GateDecision(False, "user_is_not_allowed")
                return GateDecision(True)
            if not self._current_channel_id(event):
                return GateDecision(False, "missing_channel_id")
            if self._is_aiocqhttp_platform(event):
                return GateDecision(False, "group_is_not_allowed")
            return GateDecision(False, "channel_is_not_allowed")

        return GateDecision(False, "unsupported_message_type")

    def _can_send_block_reply_now(self, event: AstrMessageEvent) -> bool:
        cooldown = self._block_reply_cooldown_seconds()
        if cooldown <= 0:
            return True

        now = time.monotonic()
        key = self._block_reply_cooldown_key(event)
        last_sent_at = self._block_reply_cooldowns.get(key)
        if last_sent_at is not None and now - last_sent_at < cooldown:
            return False

        self._block_reply_cooldowns[key] = now
        if len(self._block_reply_cooldowns) > 1024:
            expired_before = now - cooldown
            self._block_reply_cooldowns = {
                cache_key: sent_at
                for cache_key, sent_at in self._block_reply_cooldowns.items()
                if sent_at >= expired_before
            }
        return True

    async def _send_block_reply(self, event: AstrMessageEvent, reason: str) -> None:
        if self._get_event_extra(event, BLOCK_REPLY_SENT_EXTRA, False):
            return

        message_type = event.get_message_type()
        text = ""
        if message_type == MessageType.FRIEND_MESSAGE:
            text = str(
                self.config.get("private_block_reply", DEFAULT_PRIVATE_BLOCK_REPLY)
                or DEFAULT_PRIVATE_BLOCK_REPLY
            )
        elif self.config.get("group_block_reply_enabled", False):
            text = str(
                self.config.get("group_block_reply", DEFAULT_GROUP_BLOCK_REPLY)
                or DEFAULT_GROUP_BLOCK_REPLY
            )

        if not text:
            return

        if not self._can_send_block_reply_now(event):
            return

        self._set_event_extra(event, BLOCK_REPLY_SENT_EXTRA, True)
        try:
            await event.send(event.plain_result(text))
        except Exception as exc:
            logger.warning(f"access_gate: failed to send block reply: {exc}")

    @filter.event_message_type(filter.EventMessageType.ALL, priority=1_000_000)
    async def enforce_message_access(self, event: AstrMessageEvent) -> None:
        """Stop unauthorized messages before later plugin handlers run."""
        if not self._enabled():
            return

        if self._is_self_message(event):
            event.stop_event()
            return

        if self._is_gate_command(event) and event.is_admin():
            return

        try:
            decision = await self._check_access(event)
        except GateCheckError as exc:
            decision = GateDecision(False, str(exc))

        if decision.allowed:
            return

        logger.info(
            "access_gate blocked message: "
            f"platform={event.get_platform_name()} "
            f"type={event.get_message_type()} "
            f"group={event.get_group_id()} "
            f"sender={event.get_sender_id()} "
            f"reason={decision.reason}"
        )
        await self._send_block_reply(event, decision.reason)
        event.stop_event()

    @filter.on_llm_request(priority=1_000_000)
    async def on_llm_request(self, event: AstrMessageEvent, request: Any) -> None:
        """Block unauthorized sessions before AstrBot starts Agent execution."""
        if not self._enabled():
            return

        if self._is_self_message(event):
            event.stop_event()
            return

        try:
            decision = await self._check_access(event)
        except GateCheckError as exc:
            decision = GateDecision(False, str(exc))

        if decision.allowed:
            return

        logger.info(
            "access_gate blocked Agent request: "
            f"platform={event.get_platform_name()} "
            f"type={event.get_message_type()} "
            f"group={event.get_group_id()} "
            f"sender={event.get_sender_id()} "
            f"reason={decision.reason}"
        )
        await self._send_block_reply(event, decision.reason)
        event.stop_event()

    @filter.regex(r"^/?gate(?:\s|$)", priority=1_000_000)
    async def gate_command_preflight(self, event: AstrMessageEvent) -> None:
        """Let AstrBot admins manage the gate even in sessions that are not allowed yet."""
        if not self._enabled():
            return
        if event.is_admin():
            return

        await event.send(event.plain_result("只有 AstrBot 管理员可以使用 gate 管理命令。"))
        event.stop_event()

    @filter.command_group("gate")
    def gate(self):
        pass

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("status")
    async def gate_status(self, event: AstrMessageEvent):
        """查看门禁配置状态。"""
        allowed_groups = self._config_list("allowed_groups")
        allowed_channels = self._config_list("allowed_channels")
        allowed_users = self._config_list("allowed_users")
        reviewer_groups = self._config_list("authorized_reviewer_groups")
        lines = [
            "Agent 门禁状态",
            f"enabled: {self._enabled()}",
            f"user_whitelist_enabled: {self._user_whitelist_enabled()}",
            (
                "user_whitelist_override_group_rules: "
                f"{self._user_whitelist_override_group_rules()}"
            ),
            f"allowed_groups({len(allowed_groups)}): {', '.join(allowed_groups) or '-'}",
            f"allowed_channels({len(allowed_channels)}): {', '.join(allowed_channels) or '-'}",
            f"allowed_users({len(allowed_users)}): {', '.join(allowed_users) or '-'}",
            (
                "authorized_reviewer_groups"
                f"({len(reviewer_groups)}): {', '.join(reviewer_groups) or '-'}"
            ),
            f"cache_ttl_seconds: {self._cache_ttl()}",
            f"block_reply_cooldown_seconds: {self._block_reply_cooldown_seconds()}",
            f"group_block_reply_enabled: {bool(self.config.get('group_block_reply_enabled', False))}",
        ]
        yield event.plain_result("\n".join(lines))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("allow_group")
    async def gate_allow_group(self, event: AstrMessageEvent, group_id: str):
        """添加已审核通过的群。"""
        groups = self._allowed_groups()
        groups.add(str(group_id).strip())
        self._set_config_list("allowed_groups", groups)
        self._clear_group_cache(str(group_id).strip())
        yield event.plain_result(f"已允许群 {group_id} 使用 Agent。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("deny_group")
    async def gate_deny_group(self, event: AstrMessageEvent, group_id: str):
        """移除已审核通过的群。"""
        groups = self._allowed_groups()
        groups.discard(str(group_id).strip())
        self._set_config_list("allowed_groups", groups)
        self._clear_group_cache(str(group_id).strip())
        yield event.plain_result(f"已移除群 {group_id} 的 Agent 使用权限。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("allow_current")
    async def gate_allow_current(self, event: AstrMessageEvent):
        """将当前群聊或频道加入白名单。"""
        channel_id = self._current_channel_id(event)
        if event.get_message_type() != MessageType.GROUP_MESSAGE or not channel_id:
            yield event.plain_result("当前会话不是可加入白名单的群聊或频道。")
            return

        if self._is_aiocqhttp_platform(event) and event.get_group_id():
            group_id = str(event.get_group_id()).strip()
            groups = self._allowed_groups()
            groups.add(group_id)
            self._set_config_list("allowed_groups", groups)
            self._clear_group_cache(group_id)
            yield event.plain_result(f"已允许当前 QQ 群 {group_id} 使用 Agent。")
            return

        channel_key = self._channel_key(event)
        channels = self._allowed_channels()
        channels.add(channel_key)
        self._set_config_list("allowed_channels", channels)
        yield event.plain_result(f"已允许当前频道使用 Agent。\nchannel_key: {channel_key}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("deny_current")
    async def gate_deny_current(self, event: AstrMessageEvent):
        """将当前群聊或频道移出白名单。"""
        channel_id = self._current_channel_id(event)
        if event.get_message_type() != MessageType.GROUP_MESSAGE or not channel_id:
            yield event.plain_result("当前会话不是可移出白名单的群聊或频道。")
            return

        if self._is_aiocqhttp_platform(event) and event.get_group_id():
            group_id = str(event.get_group_id()).strip()
            groups = self._allowed_groups()
            groups.discard(group_id)
            self._set_config_list("allowed_groups", groups)
            self._clear_group_cache(group_id)
            yield event.plain_result(f"已移除当前 QQ 群 {group_id} 的 Agent 使用权限。")
            return

        channel_key = self._channel_key(event)
        channels = self._allowed_channels()
        channels.discard(channel_key)
        self._set_config_list("allowed_channels", channels)
        yield event.plain_result(f"已移除当前频道的 Agent 使用权限。\nchannel_key: {channel_key}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("enable_user_whitelist")
    async def gate_enable_user_whitelist(self, event: AstrMessageEvent):
        """开启用户白名单模式。"""
        self._set_config_bool("user_whitelist_enabled", True)
        yield event.plain_result("已开启用户白名单模式。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("disable_user_whitelist")
    async def gate_disable_user_whitelist(self, event: AstrMessageEvent):
        """关闭用户白名单模式。"""
        self._set_config_bool("user_whitelist_enabled", False)
        yield event.plain_result("已关闭用户白名单模式。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("enable_user_override")
    async def gate_enable_user_override(self, event: AstrMessageEvent):
        """允许用户白名单覆盖群聊/频道/私聊审核群规则。"""
        self._set_config_bool("user_whitelist_override_group_rules", True)
        yield event.plain_result("已允许用户白名单覆盖群聊/频道/私聊审核群规则。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("disable_user_override")
    async def gate_disable_user_override(self, event: AstrMessageEvent):
        """禁止用户白名单覆盖群聊/频道/私聊审核群规则。"""
        self._set_config_bool("user_whitelist_override_group_rules", False)
        yield event.plain_result("已禁止用户白名单覆盖群聊/频道/私聊审核群规则。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("allow_user")
    async def gate_allow_user(self, event: AstrMessageEvent, user_id: str):
        """添加可使用 Agent 的用户白名单。"""
        normalized_user_id = str(user_id).strip()
        users = self._allowed_users()
        users.add(normalized_user_id)
        self._set_config_list("allowed_users", users)
        yield event.plain_result(f"已允许用户 {normalized_user_id} 使用 Agent。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("deny_user")
    async def gate_deny_user(self, event: AstrMessageEvent, user_id: str):
        """移除可使用 Agent 的用户白名单。"""
        normalized_user_id = str(user_id).strip()
        users = self._allowed_users()
        users.discard(normalized_user_id)
        self._set_config_list("allowed_users", users)
        yield event.plain_result(f"已移除用户 {normalized_user_id} 的 Agent 使用权限。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("allow_current_user")
    async def gate_allow_current_user(self, event: AstrMessageEvent):
        """将当前发送者加入用户白名单。"""
        sender_id = str(event.get_sender_id() or "").strip()
        if not sender_id:
            yield event.plain_result("当前会话没有可添加的发送者 ID。")
            return

        user_value = sender_id if self._is_aiocqhttp_platform(event) else self._sender_key(event)
        users = self._allowed_users()
        users.add(user_value)
        self._set_config_list("allowed_users", users)
        yield event.plain_result(f"已允许当前用户使用 Agent。\nuser: {user_value}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("deny_current_user")
    async def gate_deny_current_user(self, event: AstrMessageEvent):
        """将当前发送者移出用户白名单。"""
        sender_id = str(event.get_sender_id() or "").strip()
        if not sender_id:
            yield event.plain_result("当前会话没有可移除的发送者 ID。")
            return

        user_value = sender_id if self._is_aiocqhttp_platform(event) else self._sender_key(event)
        users = self._allowed_users()
        users.discard(user_value)
        self._set_config_list("allowed_users", users)
        yield event.plain_result(f"已移除当前用户的 Agent 使用权限。\nuser: {user_value}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("allow_reviewer_group")
    async def gate_allow_reviewer_group(self, event: AstrMessageEvent, group_id: str):
        """添加审核权限群；群成员会自动成为群主/管理员授权白名单。"""
        normalized_group_id = str(group_id).strip()
        reviewer_groups = self._authorized_reviewer_groups()
        reviewer_groups.add(normalized_group_id)
        self._set_config_list("authorized_reviewer_groups", reviewer_groups)
        self._clear_group_cache(normalized_group_id)
        yield event.plain_result(f"已允许群 {normalized_group_id} 作为审核权限群。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("deny_reviewer_group")
    async def gate_deny_reviewer_group(self, event: AstrMessageEvent, group_id: str):
        """移除审核权限群。"""
        normalized_group_id = str(group_id).strip()
        reviewer_groups = self._authorized_reviewer_groups()
        reviewer_groups.discard(normalized_group_id)
        self._set_config_list("authorized_reviewer_groups", reviewer_groups)
        self._clear_group_cache(normalized_group_id)
        yield event.plain_result(f"已移除群 {normalized_group_id} 的审核权限群资格。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("allow_admin")
    async def gate_allow_admin(self, event: AstrMessageEvent, user_id: str):
        yield event.plain_result("该命令已停用。群聊授权请使用 /gate allow_group <群号>。")
        return
        """添加已审核通过的群主或管理员 QQ。"""
        admins = self._authorized_group_admins()
        admins.add(str(user_id).strip())
        self._set_config_list("authorized_group_admins", admins)
        yield event.plain_result(f"已允许群主/管理员 {user_id} 作为群门禁授权人。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("deny_admin")
    async def gate_deny_admin(self, event: AstrMessageEvent, user_id: str):
        yield event.plain_result("该命令已停用。群聊授权请使用 /gate deny_group <群号>。")
        return
        """移除已审核通过的群主或管理员 QQ。"""
        admins = self._authorized_group_admins()
        admins.discard(str(user_id).strip())
        self._set_config_list("authorized_group_admins", admins)
        yield event.plain_result(f"已移除群主/管理员 {user_id} 的门禁授权人资格。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @gate.command("check")
    async def gate_check(self, event: AstrMessageEvent):
        """检查当前会话是否会被允许调用 Agent。"""
        self._clear_all_cache()
        try:
            decision = await self._check_access(event)
        except GateCheckError as exc:
            decision = GateDecision(False, str(exc))

        status = "允许" if decision.allowed else "阻断"
        lines = [
            f"当前会话门禁结果: {status}",
            f"reason: {decision.reason}",
            f"platform: {event.get_platform_name()}",
            f"platform_id: {self._safe_get_platform_id(event) or '-'}",
            f"type: {event.get_message_type()}",
            f"group: {event.get_group_id() or '-'}",
            f"session: {self._safe_get_session_id(event) or '-'}",
            f"channel_key: {self._channel_key(event) or '-'}",
            f"sender: {event.get_sender_id() or '-'}",
            f"sender_key: {self._sender_key(event) or '-'}",
            f"user_whitelisted: {self._user_in_user_whitelist(event)}",
        ]
        yield event.plain_result("\n".join(lines))
