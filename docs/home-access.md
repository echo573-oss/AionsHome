# 小家入口授权

访问告警仅用于记录和提醒。点「这是我的设备」不会获得应用访问权限。启用入口授权后，聊天、API、挂载的附件和截图目录、同步以及 WebSocket 握手均经过同一层检查，之后才进入原有各接口的权限约束。

## 可用的接入方式

| 入口 | 授权依据 |
| --- | --- |
| Windows 本机 `localhost:8080` | 直接回环连接且 Host 为本机地址；带代理标记的请求不享有本机权限 |
| 手机 Cloudflare | 指定域名的 Access 签名凭据；小家还校验签发团队、应用 AUD、指定邮箱和有效期，不因 IP、Cookie 或转发标记放行 |
| 手机 Tailscale | 直接连小家的 Tailscale 地址；服务端核对实际连接的本机地址，再用 Tailscale WhoIs 确认对端地址和登记的稳定节点身份 |
| 家庭局域网直连 | 独立内网 HTTPS 域名；手机 App 或常用浏览器首次配对后可直接访问，流量留在局域网 |

Cloudflare 路由仍应启用 **Protect with Access**。启用 Tailscale 入口前，Windows 应只在 Tailscale 接口上放行相应入站流量，并关闭其他接口对异接口地址的接收（Weak Host Receive）；tailnet 策略应只放行必要设备和端口。WhoIs 说明地址归属，不能代替 Windows 的入站接口约束。仅本机可执行的高危功能沿用原有的回环和 Origin 校验。Web 请求变更和 WebSocket 拒绝跨源浏览器调用；原生 App 不发送 Origin 的调用仍需通过同样的入口授权。

## 启用前

先核对 Cloudflare 的 Access 应用、邮箱规则、AUD 与隧道路由；核对启用的防火墙规则和 Tailscale 设备。手机分别测试 Cloudflare、Tailscale 和家庭局域网；需要保留的 NAS、硬件、同步或自动化客户端也须核对，不能把它们默认加成匿名例外。原来的明文 LAN 地址不参加配对，启用后不要用它作为回退通道。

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
  },
  "lan": {
    "host": "lan.home.example.test",
    "proxy_token": "<配置在本机 HTTPS 代理和小家上的同一随机值，至少 256 位>"
  }
}
```

明确批准切换后，将 `AIONSHOME_ACCESS_POLICY` 指向该文件，并由小家进程继承环境变量。未设置变量时，旧部署不会悄悄变更接入行为；设了变量但文件缺失或不合法时拒绝启动。Cloudflare 校验使用现有环境锁定的 PyJWT，在启用前确认该依赖已安装。不启用 Cloudflare 校验时不需要加载它。启用后要从本机和手机验证页面、聊天、附件、截图与后台同步；Cloudflare 还需验证未登录不能进入以及登录后的 WebSocket。Cloudflare 的 WebSocket 在凭据到期时关闭，最长 15 分钟重新握手；未过期的登录状态不需要重新输入验证码。撤销 Tailscale 设备时，同时撤销组网权限并更新本机策略。

## 家庭 Wi-Fi 配对

1. 为内网域名配置**内网 DNS**，解析到小家电脑的局域网地址。只在局域网接口上开启 HTTPS 反代，证书必须匹配该域名且被手机和电脑信任。不要跳过证书警告，不要把这个入口挂到 Cloudflare Tunnel 或做路由器公网转发。
2. HTTPS 代理使用本机回环的 `127.0.0.1:8080` 作为上游，保留本来的内网 `Host`，正确设置转发协议，并**覆盖** `X-AionsHome-LAN-Proxy` 为策略里的随机值；既不让客户端自带值通过，也不把该值写入公开日志。只有正确的域名、HTTPS 和回环套接字加代理凭据同时满足才允许配对。代理证书、随机值与实际域名均不写进仓库。
3. 运行小家的电脑打开 `http://localhost:8080/device-access/admin`，点「生成配对码」。手机 App 点「家庭 Wi-Fi」下方的地址设置，填自己的内网 HTTPS 域名，或用浏览器打开它。把码填写在「配对这台设备」页面；码五分钟有效，只能用一次。每台设备或每个浏览器分别配对。
4. 使用时续期，闲置约 30 天过期；每 15 分钟至多落盘和更新一次浏览器期限，不会为每个素材请求写盘。设备登记的文件只保存凭据摘要，位于策略文件旁边。设备管理只允许本机直连；撤销后会拒绝新请求并关闭已有的局域网 WebSocket，但不会抹掉那台设备已经下载的离线副本。
