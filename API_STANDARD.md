# DeriveSci API 接口规范

## 响应结构

调用除了 `/api/auth/refresh` 外的 API，必须有 `Content-Type: application/json`。

后端返回的内容有如下基本结构：

```
{ "msg": "...", "code": "..." }（失败）或 { "msg": "...", "data": { ... } }（成功）
```

本文所称 API 接口的“返回值”，皆代指 `code` 字段的内容或 `data` 字段，而省略 `msg` 字段。某些路由无需接受任何通过报文正文传递的字段，此时该路由不列“接受字段”一栏；某些路由的返回值中没有 `data` 字段，此时该路由的“返回值”一栏不列 `data` 字段。

本文所称“携带登录态”，皆指携带有效 Access token。

若无特殊说明，本文所有字段都是字符串或字典类型。

## 数据库访问规范

### 用户基本信息

字段：

- `uid: int`
- `userName`
- `isAdmin: bool`
- `gender: int`
- `introduction`
- `avatar`（用户头像链接，指向 `/api/images/<id>`；文件在 image storage，不在 users 表）

### 题目列表项

字段：

- `probNo`
- `title`
- `tags: list`（每项为 `{id, title}`）
- `isOfficial: bool`
- `reviewStatus: int`
- `source`（用户基本信息或 `null`）

### 题目概要

在题目列表项基础上增加：

- `createdAt`
- `updatedAt`

### 题目详情

在题目概要基础上增加：

- `statement`
- `reviewComment`
- `answerFields: list`（每项含 `label`，取自答案 JSON 的 `label` 字段，不含标准答案）
- `firstSolNo: int | null`（该题 `solNo` 最小的题解编号，无题解时为 `null`）
- `answer: list`（可选；仅当前用户可编辑该题时返回，为完整标准答案 schema 列表，结构见下文「题目标准答案 JSON」）

### 题解列表项

字段：

- `probNo`
- `solNo: int`
- `title`
- `source`（用户基本信息或 `null`）

### 题解详情

在题解列表项基础上增加：

- `content`
- `createdAt`
- `updatedAt`
- `prob`（题目概要）
- `suggested: list`（同题其他可见题解推荐，至多 3 项，每项为题解列表项）

## API 规范

### “需要携带登录态”与“可选携带登录态”的路由规范

若某路由“需要携带登录态”，则可能有如下返回值：

- `LOGIN_REQUIRED`：未登录；
- `INVALID_TOKEN`：携带的 Access token 非法；
- `INVALID_CREDENTIALS`：携带的用户 ID 非正整数，或用户不存在；

若某路由“可选携带登录态”，则携带登录态调用该路由时可能有上述的除了 `LOGIN_REQUIRED` 外的返回值。

### 登录态管理

#### `POST /api/auth/login`

请求体：

- `userName`
- `password`

返回值：

- `INVALID_INPUT`：用户名或密码为空；
- `INVALID_CREDENTIALS`：用户名或密码错误；
- `token, user`
  - `token`：Access token；
  - `user`：用户基本信息。

若成功，响应会携带 Refresh cookie。

#### `POST /api/auth/register`

请求体：

- `userName`
- `gender: int`
- `password`
- `avatar: FileStorage`

返回值：

- `INVALID_INPUT`：用户名或密码为空，或性别字段非法；
- `REGISTRATION_FAILED`：用户名已被使用；
- `data`
  - `token`：Access token；
  - `user`：用户基本信息。

若成功，响应会携带 Refresh cookie。

#### `POST /api/auth/refresh`

调用时必须携带 Access token 和 Refresh cookie。

返回值：

- `REFRESH_TOKEN_NOT_FOUND`：未携带 Refresh cookie；
- `REFRESH_TOKEN_INVALID`：Refresh cookie 非法；
- `data`
  - `token`：新 Access token。

若成功，响应会携带新 Refresh cookie。

#### `POST /api/auth/logout`

调用时必须携带 Access token 和 Refresh cookie。

#### `POST /api/auth/unregister`

调用时必须携带登录态。

请求体：

- `password`：当前账户密码，用于二次确认。

返回值：

- `INVALID_INPUT`：未提供密码；
- `INVALID_CREDENTIALS`：密码不正确；
- `UNREGISTER_FAILED`：注销失败。

#### `PUT /api/auth/profile`

调用时必须携带登录态。请求可为 JSON，或 `multipart/form-data`（更换头像时）。

请求体：

- `userName`
- `gender: int`（可选，`0` 或 `1`–`8`）
- `introduction`（可选，用户简介）
- `avatar`：图片文件（可选）
- `currentPassword`、`password`、`passwordConfirmation`：修改密码时三者都要提供；不修改密码则省略。

返回值：

- `INVALID_INPUT`：用户名为空、未提供当前密码，或两次新密码不一致；
- `INVALID_CREDENTIALS`：当前密码不正确；
- `UPDATE_FAILED`：用户名已被使用；
- `data.user`：更新后的用户基本信息。

#### `GET /api/auth/home`

调用时必须携带登录态。返回当前用户主页数据。

返回值：

- `data`
  - `user`：用户基本信息；
  - `passedProbNos: list`：得分 100 的题目编号；
  - `uploadedProbs: list`：该用户上传且对当前用户可见的题目列表项（待审/拒绝仅作者与管理员可见，由 `Prob.viewable_for` 决定）；
  - `uploadedSolutions: list`：该用户上传且可见的题解列表项。

#### `GET /api/users/<uid>`

调用时可选携带登录态。

返回值：

- `PAGE_NOT_FOUND`：用户不存在；
- `data`：与 `GET /api/auth/home` 相同。`passedProbNos`、`uploadedProbs`、`uploadedSolutions` 均按**当前访问者**的可见性过滤（`Prob.viewable_for` / `ProbSolution.viewable_for`）。待审或已拒绝的题目及其题解，仅题目作者、题解作者或管理员可见。

### 题集

#### `GET /api/probs/collections/`

调用时可选携带登录态。

返回值：

- `data`
  - `probs: list`：当前用户可查看的题目列表，每项为题目列表项。

#### `POST /api/probs/collections/`

调用时必须携带登录态。

请求体：

- `probNo`
- `title`
- `statement`
- `tags: list`（可选，默认 `[]`，标签**名称**字符串列表；不存在的名称会自动创建）
- `answer`（可选；若出现该字段则按答案规范校验并写入，否则答案为空）
- `isOfficial: bool`（可选；仅管理员生效，默认 `true`；非管理员忽略）

返回值：

- `INVALID_INPUT`：`tags` 非列表；
- `CREATE_FAILED`：编号/标题/题面非法，编号已存在，或答案非法；
- `data`：题目详情。管理员创建的题目 `reviewStatus` 为 `1`，否则为 `-1`。

#### `GET /api/probs/tags/`

调用时可选携带登录态。

返回值：

- `data`
  - `tags: list`：全部标签，每项为 `{id, title}`，按标题字典序。

#### `GET /api/probs/tags/<tagId>`

调用时可选携带登录态。

返回值：

- `PAGE_NOT_FOUND`：标签不存在；
- `data`
  - `tag`：`id: int`、`title`、`description`、`parents: list`、`children: list`（父/子标签为 `{id, title}`，按标题字典序）；
  - `probs: list`：含该标签且当前用户可查看的题目列表项（其中 `tags` 为 `{id, title}` 列表）。

#### `POST /api/probs/collections/search-content`

调用时可选携带登录态。

请求体：

- `statement`：题面内容关键字。

返回值：

- `data`
  - `probNos: list`：内容匹配且当前用户可查看的题目编号列表。

#### `GET /api/probs/collections/<probno>`

调用时可选携带登录态。

返回值：

- `PAGE_NOT_FOUND`：题目不存在；
- `NO_ACCESS`：当前用户无权查看该题；
- `data`：题目详情。若当前用户为作者或管理员，额外包含 `answer`（完整标准答案）；否则不含该字段。

#### `PUT /api/probs/collections/<probno>`

调用时必须携带登录态。仅作者或管理员可编辑。不可修改 `probNo`。

请求体：

- `title`（可选）
- `statement`（可选）
- `tags: list`（可选，标签**名称**字符串列表；不存在的名称会自动创建）
- `answer`（可选；若出现该字段则更新答案，否则保留原答案）

返回值：

- `PAGE_NOT_FOUND`：题目不存在；
- `NO_ACCESS`：无权编辑；
- `INVALID_INPUT`：`tags` 非列表；
- `EDIT_FAILED`：标题/题面为空或答案非法；
- `data`：题目详情。

#### `DELETE /api/probs/collections/<probno>`

调用时必须携带登录态。仅作者或管理员可删除。

请求体：

- `probNo`：须与路径中的题目编号一致，用于二次确认。

返回值：

- `PAGE_NOT_FOUND`：题目不存在；
- `NO_ACCESS`：无权删除；
- `INVALID_INPUT`：未提供编号或编号不一致。

#### `POST /api/probs/collections/<probno>/set-official`

调用时必须携带登录态。仅管理员可用。

请求体：

- `isOfficial: bool`（可选；省略时在当前状态上切换）。

返回值：

- `PAGE_NOT_FOUND`：题目不存在；
- `NO_ACCESS`：非管理员；
- `data`
  - `isOfficial: bool`：更新后的官方标记。

#### `POST /api/probs/collections/<probno>/submit`

调用时必须携带登录态。题目须对当前用户可见。提交后写入 submissions 表并返回判题结果。

请求体：

- `answer`：用户答案。
  - 单空：字符串；
  - 多空：字符串列表，与题目 `answerFields` 顺序对齐（缺省空串按空答案处理）。

返回值：

- `PAGE_NOT_FOUND`：题目不存在；
- `NO_ACCESS`：无权查看该题；
- `INVALID_INPUT`：未提供 `answer`，或 `answer` 类型非法；
- `NO_ANSWER`：题目未配置标准答案；
- `data`
  - `probNo`：题目编号；
  - `submitId: int`：本次提交 ID；
  - `parsedAnswers: list`：与小题对齐；每项为用户该空解析结果的 LaTeX 字符串，解析失败为 `null`；
  - `testpoints: list`：与小题对齐；每项为该空各测试点状态名字符串列表，取值见下；
  - `isPassed: bool`：是否全部测试点正确；
  - `score: int`：得分，按测试点正确比例×100 取整（无测试点时为 `0`）；
  - `rawAnswers: list`：用户提交的原始答案字符串列表；
  - `answerFields: list`：小题标签字符串列表（与 `answerFields[].label` 对齐）；
  - `submitter`：提交者用户基本信息（或 `null`）。

#### `GET /api/probs/submissions/<submitId>`

调用时必须携带登录态。可见范围由 `Submission.viewable_for()` 决定：管理员可查看全部；题目作者可查看该题全部提交；提交者可查看自己的提交；其余人无权查看他人提交。返回结构与提交接口的 `data` 一致（重新判题得到 `parsedAnswers` / `testpoints`，`score` / `isPassed` 取库中记录）。

返回值：

- `PAGE_NOT_FOUND`：提交或题目不存在；
- `NO_ACCESS`：无权查看；
- `NO_ANSWER`：题目未配置标准答案；
- `data`：同 `POST .../submit`。

测试点状态名（`testpoints` 元素）：

- `CORRECT`：正确；
- `INCORRECT`：不正确；
- `PARSEERR`：用户答案无法解析；
- `ANSERR`：标准答案非法或无法解析；
- `EVALERR`：判题过程异常；
- `TIMEOUT`：判题超时。

题目标准答案 JSON（存库，创建/编辑题目时的 `answer` 字段）形如：

```
[
  {
    "label": "小题标签",
    "tps": [[{}, "x^2/2+C"], [{"n": 1}, "2"]],
    "mode": "exact",
    "imag_variables": ["z"]
  }
]
```

- `label`（可选）：对应详情 `answerFields[].label`；
- `tps`：测试点列表；每项为 `[context, gold]`（`context` 为变量代入表，`gold` 为标准答案字符串），或仅 `gold` 字符串；
- `mode`（可选）：`exact`（默认）或 `antiderivative`（不定积分，允许差常数）；
- `imag_variables`（可选）：非实数变量名列表；默认全部变量为实数；
- `variables`（可选）：`antiderivative` 模式下的积分变量名列表。

#### `POST /api/probs/collections/<probno>/solutions/`

调用时必须携带登录态。题目须对当前用户可见。

请求体：

- `title`
- `content`

返回值：

- `PAGE_NOT_FOUND`：题目不存在；
- `NO_ACCESS`：无权查看该题；
- `CREATE_FAILED`：标题/内容为空；
- `data`：题解详情。`solNo` 由服务端分配。

#### `GET /api/probs/collections/<probno>/solutions/<solno>`

调用时可选携带登录态。

返回值：

- `PAGE_NOT_FOUND`：题解不存在；
- `NO_ACCESS`：当前用户无权查看该题解；
- `data`：题解详情。

#### `PUT /api/probs/collections/<probno>/solutions/<solno>`

调用时必须携带登录态。仅作者或管理员可编辑。

请求体：

- `title`（可选）
- `content`（可选）

返回值：

- `PAGE_NOT_FOUND`：题解不存在；
- `NO_ACCESS`：无权编辑；
- `EDIT_FAILED`：标题或内容为空字符串；
- `data`：题解详情。

#### `DELETE /api/probs/collections/<probno>/solutions/<solno>`

调用时必须携带登录态。仅作者或管理员可删除。

请求体：

- `title`：须与该题解标题完全一致，用于二次确认。

返回值：

- `PAGE_NOT_FOUND`：题解不存在；
- `NO_ACCESS`：无权删除；
- `INVALID_INPUT`：未提供标题或标题不一致。

### 图片

图片以独立资产（UUID）存储：二进制在磁盘，库中仅元数据。编辑器通过 draft session 上传，正文提交时带 `draftSessionId` 绑定。Markdown 使用 `/api/images/<uuid>`。

#### `POST /api/images/drafts`

可选 `purpose`、`intendedOwnerType`、`intendedOwnerId`。返回 `draftSessionId`、`expiresAt`。

#### `DELETE /api/images/drafts/<sessionId>`

放弃草稿并删除未绑定图片。

#### `POST /api/images/drafts/<sessionId>/files`

`multipart` 字段 `images`。返回资产列表（含绝对 `url`）。

#### `POST /api/images/drafts/<sessionId>/commit`

`ownerType` + `ownerId` + 可选 `markdown`，按引用绑定。

#### `GET /api/images/?ownerType=&ownerId=`

管理列表。

#### `GET|PUT|DELETE /api/images/<imageId>`

读图 / 换图 / 删除。

题目、题解、评论的创建与更新可传 `draftSessionId`。

### 讨论区

#### `GET /api/comments/?postType=&postIdent=`

调用时可选携带登录态。对应内容需对当前用户可见。

返回值：

- `PAGE_NOT_FOUND` / `NO_ACCESS`；
- `data.comments: list`：顶层评论，每项含 `cmtId`、`content`、`createdAt`、`postType`、`postIdent`、`replyToId`、`user`、`replyToUser`、`canDelete`、`replies`（扁平化子评论列表）。

#### `POST /api/comments/`

调用时必须携带登录态。

请求体：`postType`、`postIdent`、`content`，可选 `replyToId`。

返回值：

- `INVALID_INPUT` / `PAGE_NOT_FOUND` / `NO_ACCESS`；
- `data.comment`、`data.isReply`。

#### `DELETE /api/comments/<cmtId>`

调用时必须携带登录态。仅作者或管理员可删。

返回值：

- `PAGE_NOT_FOUND` / `NO_ACCESS`。

### 私信

私信正文为 Markdown；图片走统一 draft session，提交时传 `draftSessionId`，绑定 `ownerType=message`。客户端手动刷新会话，不轮询。

#### 私信消息项

字段：

- `msgId: int`
- `content`
- `createdAt`
- `fromMe: bool`
- `sender`（用户基本信息或 `null`）
- `receiver`（用户基本信息或 `null`）
- `canDelete: bool`

#### `GET /api/messages/`

调用时必须携带登录态。返回当前用户的会话列表（按最近消息时间倒序）。

返回值：

- `data.conversations: list`：每项含
  - `peer`：对方用户基本信息；
  - `lastMessage`：`msgId`、`content`（预览截断）、`createdAt`、`fromMe: bool`；
  - `unreadCount: int`。

#### `GET /api/messages/unread-count`

调用时必须携带登录态。

返回值：

- `data.unreadCount: int`：未读私信总数。

#### `GET /api/messages/<uid>`

调用时必须携带登录态。返回与用户 `uid` 的全部私信（时间升序），并将该会话标为已读。

返回值：

- `INVALID_INPUT`：与自己对话；
- `PAGE_NOT_FOUND`：对方不存在；
- `data.peer`：对方用户基本信息；
- `data.messages: list`：私信消息项列表。

#### `POST /api/messages/<uid>`

调用时必须携带登录态。向用户 `uid` 发送一条私信。

请求体：

- `content`：Markdown 正文；
- `draftSessionId`（可选）：正文中图片的草稿会话。

返回值：

- `INVALID_INPUT`：空内容或发给自己；
- `PAGE_NOT_FOUND`：对方不存在；
- `IMAGE_BIND_FAILED`：图片绑定失败（消息不会保留）；
- `data.message`：私信消息项。

#### `DELETE /api/messages/items/<msgId>`

调用时必须携带登录态。仅发送者或管理员可删，且须在发送后 3 分钟内。`canDelete` 字段反映同一规则。

返回值：

- `PAGE_NOT_FOUND` / `NO_ACCESS`。
