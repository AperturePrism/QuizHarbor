# 图片源文件

`banner.html` / `architecture.html` 是 `docs/images/` 里 PNG 的源文件，
用 Chrome 无头渲染得到，改图直接改这两个文件再重跑：

```bash
# banner（GitHub social preview 标准尺寸 1280×640）
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless --disable-gpu --hide-scrollbars \
  --window-size=1280,640 --screenshot=docs/images/banner.png \
  "file://$PWD/docs/source/banner.html"

# 架构图（2 倍图，显示时由 Markdown 缩放）
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless --disable-gpu --hide-scrollbars \
  --force-device-scale-factor=2 --window-size=2400,1440 \
  --screenshot=docs/images/architecture.png \
  "file://$PWD/docs/source/architecture.html"
```

配色取自 `webui/static/css/base.css` 的 CSS 变量，改主题色时记得同步。
