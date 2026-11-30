# 小家入口授权

访问告警仅用于记录和提醒。点「这是我的设备」不会获得应用访问权限。启用入口授权后，聊天、API、挂载的附件和截图目录、同步以及 WebSocket 握手均经过同一层检查，之后才进入原有各接口的权限约束。

## 可用的接入方式

| 入口 | 授权依据 |
| --- | --- |
| Windows 本机 `localhost:8080` | 直接回环连接且 Host 为本机地址；带代理标记的请求不享有本机权限 |
| 手机 Cloudflare | 指定域名的 Access 签名凭据；小家还校验签发团队、应用 AUD、指定邮箱和有效期，不因 IP、Cookie 或转发标记放行 |
| 手机 Tailscale | 直接连小家的 Tailscale 地址；服务端核对实际连接的本机地址，再用 Tailscale WhoIs 确认对端地址和登记的稳定节点身份 |
| 普通 LAN 地址直连 | 不再把同一 Wi‑Fi 或一个局域网 IP 当身份；在家用已授权的 Tailscale 或 Cloudflare 也可以 |

Cloudflare 路由仍应启用 **Protect with Access**。启用 Tailscale 入口前，Windows 应只在 Tailscale 接口上放行相应入站流量，并关闭其他接口对异接口地址的接收（Weak Host Receive）；tailnet 策略应只放行必要设备和端口。WhoIs 说明地址归属，不能代替 Windows 的入站接口约束。仅本机可执行的高危功能沿用原有的回环和 Origin 校验。Web 请求变更和 WebSocket 拒绝跨源浏览器调用；原生 App 不发送 Origin 的调用仍需通过同样的入口授权。

## 启用前

先核对 Cloudflare 的 Access 应用、邮箱规则、AUD 与隧道路由；核对启用的防火墙规则和 Tailscale 设备。手机分别测试 Cloudflare 和 Tailscale；需要保留的 NAS、硬件、同步或自动化客户端也须核对，不能把它们默认加成匿名例外。原来的普通 LAN 直连不会自动放行，不能把它当作启用后的回退通道。

入口策略文件只放在本机私有位置，不提交到 Git。以下均为示例值；可以只启用其中一个远程入口。Tailscale 的 `nodes` 填 `tailscale whois --json` 返回的 `Node.StableID`，不是 IP、机器名或访问告警的设备标签。

```json
{
  "cloudflare": {
    "host": "home.example.test",
    "team": "example-team",
    "aud": "<Access 应用的 64 字符 AUD>",
    "email": "owner@example.test"
  },
  "tailscale": {
    "local_ip": "100.64.0.1",
    "nodes": ["<已核对的手机 StableID>"]
  }
}
```

明确批准切换后，将 `AIONSHOME_ACCESS_POLICY` 指向该文件，并由小家进程继承环境变量。未设置变量时，旧部署不会悄悄变更接入行为；设了变量但文件缺失或不合法时拒绝启动。Cloudflare 校验使用现有环境锁定的 PyJWT，在启用前确认该依赖已安装。不启用 Cloudflare 校验时不需要加载它。启用后要从本机和手机验证页面、聊天、附件、截图与后台同步；Cloudflare 还需验证未登录不能进入以及登录后的 WebSocket。Cloudflare 的 WebSocket 在凭据到期时关闭，最长 15 分钟重新握手；未过期的登录状态不需要重新输入验证码。撤销 Tailscale 设备时，同时撤销组网权限并更新本机策略。
