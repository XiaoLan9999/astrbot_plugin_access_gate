# AstrBot Agent 门禁

面向 AstrBot 的 Agent 调用门禁插件。QQ 私聊仍使用 OneBot 好友/群成员检查；群聊和频道使用白名单放行。

## 规则

- QQ 私聊：用户必须是机器人好友，并且属于 `authorized_reviewer_groups` 中任意一个私聊审核群。
- QQ 群聊：群号在 `allowed_groups` 内就允许调用 Agent，不再检查群主/管理员或好友关系。
- KOOK、Discord、Slack 等频道：当前会话键在 `allowed_channels` 内就允许调用 Agent。
- 拦截提示支持冷却：同一个私聊、群聊或频道在 `block_reply_cooldown_seconds` 内最多发送一次提示。
- QQ 私聊检查 OneBot API 失败时默认阻断。

## 管理命令

以下命令仅 AstrBot 全局管理员可用：

```text
/gate status
/gate allow_current
/gate deny_current
/gate allow_group <QQ 群号>
/gate deny_group <QQ 群号>
/gate allow_reviewer_group <私聊审核群号>
/gate deny_reviewer_group <私聊审核群号>
/gate check
```

建议用 `/gate allow_current` 授权当前群聊或频道：

- 在 QQ 群里执行：自动写入 `allowed_groups`。
- 在 KOOK、Discord、Slack 等频道里执行：自动写入 `allowed_channels`。

`/gate check` 会显示当前会话的 `channel_key`，方便排查或手动配置。

如果你的 AstrBot 唤醒前缀不是 `/`，请按你的实际唤醒前缀发送命令。

## 注意

AstrBot 核心自带 ID 白名单运行在插件之前。如果核心白名单已经拦截某个会话，本插件无法绕过它。建议关闭核心 ID 白名单，或至少确保管理员会话能通过核心白名单。
