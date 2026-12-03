# 对话通用 chip 接口

浏览器插件提供 chip 的内容，Open WebUI 负责输入框与聊天记录的显示、预览、删除和保存。新增类型只需修改插件，不需要在宿主增加类型列表。宿主统一使用文字标签和纯文本预览，不执行插件传来的 HTML 或脚本。

## 插入

沿用已绑定侧栏的 `postMessage` 通道，统一通过 `composer.insertChip` 插入。插件和宿主需配套更新到支持此接口的版本。宿主在 `openwebui:remote-status` 中返回 `capabilities: { inlineChips: 1 }`，声明接口版本。

```js
frame.contentWindow.postMessage({
  type: 'openwebui:request',
  method: 'composer.insertChip',
  bindingId,
  requestId: crypto.randomUUID(),
  draftKey,
  chip: {
    type: 'my-plugin.document',
    label: '文档引用',
    title: '接口说明',
    text: '请参考以下文档：\n完整文档内容……',
    preview: '文档来源与摘要……'
  }
}, openWebUIOrigin);
```

- `type`：插件自行命名的非空字符串，建议使用命名空间。
- `label`：非空类型标签，例如“网页选文”。
- `title`：显示标题，可为空。
- `text`：非空正文，完整交给模型；复制与文本导出也使用它。
- `preview`：可选预览文字，不填时显示 `text`。

宿主沿用当前来源、账号绑定、编辑器与 `draftKey` 检查；通过 `openwebui:response` 返回原有的 `ok`、`requestId` 和插入回执。预览标题与正文均作为文字处理。浏览器引用的内容和原有截断规则位于插件 `src/shared/browser-reference.ts`。

标签页列表 `openwebui:browser-tabs` 的每个条目必须携带同格式的 `chip`。宿主直接使用插件提供的 chip 插入，输入框和历史消息均由宿主渲染。

## 消息保存

`message.content` 保持完整正文，另外保存可选字段：

```ts
type InlineChipRange = {
  start: number;
  end: number;
  chip: {
    type: string;
    label: string;
    title: string;
    preview?: string;
  };
};
// message.chips?: InlineChipRange[]
```

`start` 包含、`end` 不包含，使用 JavaScript 字符串的 UTF-16 位置，必须有序且互不重叠。chip 原文直接来自 `content.slice(start, end)`，不重复保存 `text`。位置由编辑器展开 chip 时计算，模型请求仍只提取正文和原有附件字段。

输入框、普通历史、排队预览和运行中的补充消息共用显示组件。草稿恢复、失败恢复、队列发送、项目首页交接及侧聊分支保留 chip 信息。消息编辑继续使用展开的原文：未改动前缀与后缀中的 chip 保留并调整位置，涉及编辑的部分展开为普通文字；多处编辑之间的 chip 也可能展开，避免猜测位置。

旧消息缺少 `chips` 时继续显示原文，不按中文前缀猜测。旧草稿 JSON 和剪贴板引用在读取时转换成通用 chip。普通历史存储无需数据库迁移；补充输入接口的 `chips` 字段可选，没有该字段时按普通文字处理。
