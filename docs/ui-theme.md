# 支持可选绿色主题和本机标题、图标设置

启动前可设置 BTB_THEME=green 使用绿色主题，BTB_UI_TITLE 设置窗口与页头标题，BTB_UI_ICON 指向本地 .ico 文件用于页头与浏览器图标。Windows 通过 main.spec 构建时可用 BTB_BUILD_ICON 指定程序图标。

不设变量时沿用项目标题、图标、配色与署名。只使用自己有权使用的本机图标。已生成的可执行文件图标需重新构建才会更新。
