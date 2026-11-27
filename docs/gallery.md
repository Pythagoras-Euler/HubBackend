# 车队画廊

- Hub `/gallery`：浏览图片、描述、收藏数；登录后可收藏或取消收藏。
- `manage_gallery` 或管理员：导入外部 HTTPS 图床图片、内部上传、编辑可选描述、选择公开展示、置顶、排序和删除。编辑后点击保存；取消不修改画廊配置。
- 单张图片最多 **30 MiB（31,457,280 字节，含边界）**；支持 JPEG、PNG、WebP、GIF。图片解析上限 4000 万像素；外部导入校验公网地址、文件格式、响应大小，暂不支持重定向。
- 旧数据默认公开、不置顶，旧 `title` 作为描述。图片 URL 决定稳定 ID；修改描述、排序、展示、置顶不会清空收藏。
- 勾选展示的图片进入 `/fleet/gallery.html`，包含完整描述和收藏数；该页面收藏入口进入 Hub 登录画廊。置顶会自动开启展示，所有置顶图片按管理排序出现在 `/fleet/` 主页。
- 收藏表 `gallery_favorite` 使用 `(image_id, uid)` 联合主键，重复提交不会重复计数；浏览器不决定收藏数，也不能指定其他用户身份。

## 存储与部署

内部文件保存于 `/app/runtime/gallery`，复用 Compose 的 `backend_config` 持久卷；可用 `HUB_GALLERY_DIRECTORY` 改变路径（须自行挂载持久化目录）。取消编辑或删除画廊条目不会物理删除文件，保留旧链接和恢复能力；备份须覆盖 runtime 卷和数据库。

`client-config` 插件初始化自动创建收藏表，无须手动修改旧配置。发布时同时更新 Backend、Frontend、Nginx 模板并重建容器；Nginx API 代理的 `client_max_body_size` 为 `30m`。若还有外层代理，应允许相同大小的请求体。

新增接口（在 API prefix 下）：

| 方法与路径 | 用途 |
| --- | --- |
| GET `/client/gallery` | 匿名返回公开图片；携带管理账号 token 可查看全部；返回收藏数及个人收藏状态 |
| POST `/client/gallery/images?source=upload` | 原始二进制内部上传（管理权限） |
| POST `/client/gallery/images?source=external` | JSON `{ "url": "https://…" }` 外部导入（管理权限） |
| GET `/client/gallery/assets/{sha256}` | 获取持久化图片 |
| PATCH `/client/config/global/gallery` | 保存列表与描述/展示/置顶等元数据（管理权限） |
| PUT `/client/gallery/{image_id}/favorite` | JSON `{ "favorite": true/false }` 幂等收藏（登录） |

本地验证：`python -m unittest discover -s tests -p test_gallery.py -v`；Frontend `node node_modules/vitest/vitest.mjs run src/routes/gallery.test.jsx src/routes/fleet-gallery.test.js` 和 `node node_modules/vite/bin/vite.js build`。接口单元测试隔离生产数据库；真实 MariaDB/Redis 与生产部署未在本地集成验证。
