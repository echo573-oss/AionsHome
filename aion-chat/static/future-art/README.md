# 寄往以后 · 可独立迁移的信箱美术包

整包复制此目录即可归档。只部署时保留 theme.css、motifs.js 和 runtime/（含字体许可）。所有素材路径相对于本包，原图和参考图不参与运行。无需小家接口、构建工具或网络字体。

- original/：六张制作原图，PNG。garden 是最终的疏枝版；paper 包含象牙白纸纹、纸边和邮戳，strip 是撕边条件纸条。grain 是不含邮戳的纸纹。
- runtime/：同名 WebP，按原画等比缩放，未裁剪透明留白。garden 1086×1448、paper 960×640、strip 720×240、flora 和 wax 各 768×512。grain 将 512px 方块四向镜像拼成 1024px 无缝纹理。由浏览器画布以质量 0.92 编码。song.woff2 为项目已有 Noto Serif SC 字体副本，随附 SIL OFL 许可。
- [信件参考](reference/mailbox.png) 决定纸张和装饰；[底图参考](reference/background-only.png) 只决定背景，不采用彩纸或图中文字。[最终实装](reference/rendered.png) 为虚构样信的浏览器截图，不是信件数据。
- theme.css：色板、字体、图集坐标及纸边切片。motifs.js：可选的纯匹配函数 selectMailMotif(分类文字, 稳定标识)，按顺序匹配，未知分类按标识散列；也可完全不用脚本，直接指定 0–5。

## 图集索引

行列从 1 开始。植物 3 列 × 2 行；火漆 4 列 × 3 行，每对左完整、右破裂。请按整图比例定位，不要对单格高度取整。

|编号|植物（行/列）|火漆（行/完整列→破裂列）|
|---|---|---|
|0|粉花 1/1|朱砂 1/1→2|
|1|蕨叶 1/2|苔绿 1/3→4|
|2|麦穗 1/3|古金 2/1→2|
|3|勿忘我 2/1|雾蓝 2/3→4|
|4|紫花 2/2|淡紫 3/1→2|
|5|满天星 2/3|古铜 3/3→4|

## 最小使用示例

以下假设页面和 theme.css 同级。容器与图标尺寸由使用方决定；mail-broken 只切换火漆，不判断业务状态。

```html
<link rel="stylesheet" href="./theme.css">
<div data-mail-art style="padding:24px;font-family:MailSong,serif">
  <article class="mail-paper" data-motif="3" style="padding:28px">
    <span class="mail-flora" style="display:inline-block;width:68px;height:90px"></span>
    <span class="mail-wax" style="display:inline-block;width:45px;height:40px"></span>
    <span class="mail-wax mail-broken" style="display:inline-block;width:45px;height:40px"></span>
  </article>
</div>
```

也可让装饰附着于伪元素：mail-strip、mail-sprig 使用 ::before，mail-seal、mail-leaf 使用 ::after。由使用方设置 content、位置及尺寸。纸张可通过 --paper-edge 设置九切片边宽。

[读信页实装](reference/reader.png)：使用虚构信件与本地测试音频展示朗读、留言及收起操作。

长信使用 mail-paper mail-continuous，容器设 position: relative 和 isolation: isolate，保留 ::after 给固定比例纸纹。邮戳与纸边仍由 paper 提供。

[窄屏信匣](reference/mobile.png)：宽度不超过 600px 时为单列，更宽的页面保持双列。
