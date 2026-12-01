# 小家怎么连：在家、出门、重启后

## 平时选哪个入口？

| 场景 | 怎么打开 |
| --- | --- |
| 在运行小家的电脑上 | 打开 [小家聊天](http://localhost:8080/chat)，不需要配对。 |
| 手机连着家里 Wi-Fi | App 里选 **家庭 Wi-Fi**。浏览器也可以用这个按钮下方显示的 HTTPS 地址。走的是家里内网，不绕公网。 |
| 出门 | 选 **户外 Tailscale** 或 **户外 Cloudflare**。Tailscale 连不上或不稳定，就换 Cloudflare；它走自己的邮箱验证码登录。 |

原来的局域网 HTTP 地址不再用。Cloudflare 同时帮**内网域名**做解析，但不代理这条 Wi-Fi 线路；它和 App 的**户外 Cloudflare**入口不是一回事。NAS WebDAV 没参与这套接入。

## 换手机或换浏览器，怎么配对？

1. 在运行小家的电脑上打开[局域网设备管理](http://localhost:8080/device-access/admin)，点 **生成配对码**。
2. 新设备连家里 Wi-Fi，打开小家的内网 HTTPS 地址，在 **配对这台设备** 页面输入这个码。码 **5 分钟有效，只能用一次**。
3. 配对成功后，平常打开不用再输码。使用时会自动续期，**约 30 天没使用才会过期**。同一手机的 App 和浏览器要分别配对；换 IP 不用重配。要撤销旧设备，也回到电脑的设备管理页。

## 电脑重启后，手机连不上怎么办？

**先看电脑上的小家，再看内网 HTTPS。** 这是两个程序：小家主服务用 **8080**，内网 HTTPS 代理 **Caddy** 用 **443**。

1. 电脑上的 [小家聊天](http://localhost:8080/chat) **也打不开**：先启动小家。Caddy 会在 Windows 登录后尝试自动启动，等小家就绪再接入。
2. 电脑上的小家正常，**只有家庭 Wi-Fi 打不开**：双击电脑桌面的 **「重启小家内网 HTTPS」**。它只重启 Caddy，不会停小家，也不需要重新配对。
3. 快捷方式提示失败：看下面的启动日志。若提示 **Wi-Fi 地址变了**，要同步调整内网域名的解析和 Caddy 的监听地址；若 **443 被占用**，先查是哪个程序，不要盲目关。若手机报的是**证书错误**，查证书，不用重配。

## 工具和日志放哪儿？

这一台电脑的 Caddy 放在 `D:\app-tools\aionshome-lan-stage`，是独立程序，没有装成 Windows 服务。下面的路径都从这个目录算起：

| 要找什么 | 文件 |
| --- | --- |
| Caddy 程序 | `caddy.exe` |
| 桌面快捷方式和 Windows 登录启动用的脚本 | `Start-AionsHomeLanHttps.ps1` |
| 正式配置 | `live-access\Caddyfile` |
| 看启动检查为什么失败 | `live-access\launcher.log` |
| 看 Caddy 自己的报错 | `live-access\https.stderr.log` |

**用 `live-access\Caddyfile`，别用 `Caddyfile.lan-test`。** 后者只会显示旧测试页；正式配置含内部凭据，不要整份转发。

具体授权与部署细节见[小家入口授权](./home-access.md)。
