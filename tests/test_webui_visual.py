"""前端视觉回归：把「看着坏了」的几处固定成断言。

这里不看后端行为，只拦那些「功能都对、界面却塌了」的回归 ——
它们不会让任何一条接口测试变红，但用户一打开就看得见：

  1. 卡片系列名的 .series 类和侧栏 .side-block.series 撞名，
     把侧栏那块压到 38% 宽（系列名全截断、维度切换被挤扁）；
  2. 侧栏内容超过一屏时，月份被压成 0 高、页脚的「刷新」被顶出可视区；
  3. 订阅的演员 ID、元数据番号、设置项输入框没写样式，在深色面板里落回白色默认框；
  4. disabled 的按钮和可点的长得一模一样（「保存全部改动」「全部应用」「取消」）；
  5. .ghost 的 flex:1 让「关闭 / 刷新待办 / 同步附件」被拉成巨宽按钮；
  6. 弹层的「关闭」借用 26px 见方的 .iconbtn，两个字被挤成竖排并溢出；
  7. 下载队列每 3 秒整块重绘，把用户翻到的位置拉回顶部。
"""
from __future__ import annotations

import re
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "app" / "webui.html"


def html() -> str:
    return PAGE.read_text(encoding="utf-8")


def css(page: str) -> str:
    m = re.search(r"<style>(.*?)</style>", page, re.S)
    assert m, "页面里找不到 <style> 块"
    return m.group(1)


def script(page: str) -> str:
    m = re.search(r"<script>(.*?)</script>", page, re.S)
    assert m, "页面里找不到 <script> 块"
    return m.group(1)


# ---------------------------------------------------------------- 1. 类名冲突

def test_card_series_class_does_not_collide_with_sidebar_block():
    """卡片系列名必须用独立类名：`.series` 的 max-width:38% 会把侧栏筛选块压扁。

    卡片简化成「海报 + 标题」后，系列名不再显示在卡片上，但类名纪律不变 ——
    弹层里的系列行也不能用裸 `.series`。
    """
    page = html()
    # 全页不应有裸 `.series{...}` 规则（那会把 .side-block.series 一起改掉）
    assert re.search(r"\n\s*\.series\{", css(page)) is None, \
        "还有 .series{} 规则，侧栏系列块会被它压成 38% 宽"
    # 弹层里的系列行用独立类名
    assert ".drow{" in css(page), "弹层的信息行要有自己的类名"


# ---------------------------------------------------------------- 2. 侧栏可滚

def test_sidebar_middle_scrolls_and_footer_stays():
    """系列 / 月份放进独立滚动容器，页脚不参与压缩。"""
    page = html()
    assert 'class="side-mid"' in page, "侧栏应有一个可滚动的中段容器"
    assert ".side-mid{" in css(page) and "overflow-y:auto" in css(page), "中段要能滚动"
    # 旧写法：两块各自 max-height，超过一屏就把月份压成 0 高
    assert ".side-block.series{max-height" not in css(page)
    assert ".side-block.month{max-height" not in css(page)
    # 页脚是固定项，不被 flex 压缩
    assert ".side > .brand, .side > .stat, .side > .navmain, .side > .side-foot{flex:none}" in css(page)


# ---------------------------------------------------------------- 3. 输入框

def test_panel_text_inputs_are_themed():
    """深色面板里的文本框统一深色底，别落回浏览器默认白框。"""
    c = css(html())
    assert '.panel input[type="text"]' in c, "要有 .panel input[type=text] 的统一样式"
    assert "background:rgba(0,0,0,.6)" in c
    # 三个曾经是白框的输入点仍在（#meta-code / #sub-actor 是 text input，.sval 同理）
    assert 'id="meta-code" type="text"' in html()
    assert 'id="sub-actor" type="text"' in html()
    assert 'el("input", "sval"' in html(), "设置项输入框要带 sval 类"
    assert '.panel input[type="password"]' in c, "密钥输入框也要深色样式"


# ---------------------------------------------------------------- 4. 禁用态

def test_disabled_buttons_look_disabled():
    c = css(html())
    assert "button:disabled{" in c, "禁用态必须有视觉差异"
    rule = c[c.index("button:disabled{"):c.index("button:disabled{") + 200]
    assert "opacity" in rule and "not-allowed" in rule


# ---------------------------------------------------------------- 5. ghost 宽度

def test_ghost_buttons_do_not_stretch_by_default():
    """只有侧栏底部那两个按钮平分宽度，其余按内容取宽。"""
    c = css(html())
    # 只允许 `.side-actions .ghost{flex:1}` 这一种写法（前面必须另有选择器）
    assert not re.search(r"\n\s*\.ghost\{flex:1", c), \
        ".ghost 不该默认 flex:1，否则「关闭」被拉成巨宽"
    assert ".side-actions .ghost{flex:1}" in c


# ---------------------------------------------------------------- 6. 弹层关闭

def test_modal_close_button_has_room_for_text():
    page = html()
    assert "关闭" in page
    assert ".iconbtn.txt{" in css(page), "文字版 iconbtn 要放开宽度"
    # 归档详情换成右上角圆形图标按钮，其余弹层仍是文字版
    assert page.count('el("button", "iconbtn txt", "关闭")') == 3, \
        "详情 / 磁力预览 / 播放器的关闭按钮要带 txt 类"
    assert page.count('el("button", "dclose", "✕")') == 1, \
        "归档详情用固定尺寸的图标关闭按钮"
    assert ".dclose{" in css(page)


# ---------------------------------------------------------------- 7. 队列滚动

def test_queue_keeps_scroll_position_on_poll():
    js = script(html())
    body = js[js.index("async function loadJobs"):js.index("// ── 任务时间线")]
    assert "scrollTop" in body, "轮询更新队列时要保留滚动位置"
    assert "box.scrollTop = keepTop" in body


def test_queue_poll_is_incremental_not_full_rebuild():
    """3 秒一次的轮询不能整块重绘：那是队列「一直在闪」的根因。

    整块清空再重建会丢掉 hover、展开的时间线、滚动锚点。
    """
    js = script(html())
    assert "function renderQueueBlock(" in js
    assert "const QUEUE_NODES = new Map()" in js
    # 内容没变就复用节点
    assert "if (old && old.sig === item.sig)" in js
    # 队列块里不能再出现整块清空
    body = js[js.index("async function loadJobs"):js.index("// ── 运行日志")]
    assert 'box.textContent = ""' not in body, "队列轮询不许整块清空"


# ---------------------------------------------------------------- 8. 视图切换

def test_non_archive_views_hide_filter_bar():
    js = script(html())
    body = js[js.index("function showView"):js.index("function showArchive() {")]
    assert 'activefilters' in body, "切走归档视图时筛选条要一起收起"
    assert "closeSide()" in body, "窄屏选完视图要收起抽屉，否则抽屉挡住整个界面"


# ---------------------------------------------------------------- 9. 搜索框搜资源

def test_search_box_can_search_online_resources():
    """搜索框不再只筛本地：输入番号回车 / 「搜资源」能去网上找磁力。"""
    page = html()
    js = script(page)
    assert 'id="resbtn"' in page, "结果条要有「搜资源」入口"
    assert "function searchResources" in js
    assert '"/api/magnets?code="' in js, "资源搜索走磁力搜索接口"
    assert 'codeOfQuery' in js, "要从关键词里认出番号"
    body = js[js.index('$("q").addEventListener("keydown"'):]
    assert "searchResources(" in body, "回车要直接搜资源"


def test_resource_results_hidden_outside_archive():
    js = script(html())
    body = js[js.index("function showView"):js.index("function showArchive() {")]
    assert "resource-slot" in body, "切到设置/元数据时资源面板要跟着收起"


def test_resource_rows_offer_explicit_download():
    """搜到候选不等于开下：必须点「提交云添加」才进队列。"""
    js = script(html())
    body = js[js.index("async function searchResources"):js.index("// ── 顶栏类型切换")]
    assert "downloadCandidate(" in body, "每条候选要有提交入口"
    assert "点「提交云添加」才进队列" in js, "提示要说明搜索本身不落任务"
    assert "下载" not in body, "候选的入口不该再叫「下载」（本地下载已取消）"


def test_added_badge_blocks_duplicate_submit():
    """云盘里已有的候选：标出来并禁用提交，别让用户白等一轮落地。"""
    js = script(html())
    body = js[js.index("function renderCandidates"):js.index("// ── 顶栏类型切换")]
    assert "added_exact" in body, "要看候选是不是已添加"
    assert "added_code" in body, "同番号别的版本也要提示"
    assert "已在云盘" in body, "按钮要说明为什么不能提交"
    assert "dl.disabled = true" in body, "已添加的候选不该能提交"
    # 两类标记的样式都要有，否则用户看不出区别
    styles = css(html())
    assert ".tag.added" in styles, "已添加要有样式"
    assert ".tag.added-code" in styles, "同番号别的版本要有样式"


def test_archive_card_is_poster_only_with_detail_popup():
    """归档卡片只留海报 + 标题；详细信息在点开的弹层里。"""
    page = html()
    js = script(page)
    styles = css(page)
    body = js[js.index("function card(t) {"):js.index("function showArchiveDetail(")]
    # 卡片上不再渲染信息标签行、底栏、演员胶囊
    assert "card-body" not in body, "卡片不该再有信息标签行"
    assert "card-foot" not in body, "卡片不该再有底栏"
    assert "actor-chip" not in body, "卡片不该再有演员胶囊"
    # 海报 + 标题 + 番号·日期 + 题材胶囊
    assert "card-cover" in body, "卡片要有海报"
    assert "card-title" in body, "卡片要有标题"
    assert "card-meta" in body, "标题下要有番号·日期行"
    assert "chip-tag" in body, "卡片要有题材胶囊"
    # 点海报开详情
    assert "showArchiveDetail(t)" in body, "点海报要开详情弹层"
    # 详情弹层在
    assert "function showArchiveDetail(" in js, "要有归档详情弹层"
    detail = js[js.index("function showArchiveDetail("):js.index("// 删除归档：")]
    for field in ("片商", "演员", "评分", "云盘路径", "文件"):
        assert field in detail, f"详情里应有「{field}」"
    assert "改名" in detail and "删除" in detail, "详情里要有维护动作"
    # 手动刮削：先看差异再写入
    assert "手动刮削" in detail, "详情里要有手动刮削入口"
    assert "/api/scrape/preview" in detail, "手动刮削要先拉差异预览"
    assert "/api/scrape/sync" in detail, "确认后才写入"
    # 竖版海报，列宽按海报比例收紧
    assert "aspect-ratio:800/536" in styles, "封面比例要跟 JavBus 原图一致（800×536）"
    assert "minmax(200px, 1fr)" in styles, "网格列宽要适配竖版海报"


def test_code_of_query_normalizes():
    """SSIS123 / ssis_123 / FC2 PPV 4519894 都要认成标准番号。"""
    js = script(html())
    body = js[js.index("function codeOfQuery"):js.index("const resState")]
    assert "FC2-PPV-" in body and "toUpperCase()" in body


# ---------------------------------------------------------------- 10. 预览图灯箱

def test_preview_images_open_in_place_not_new_tab():
    """预览图/截图点开要走站内灯箱：以前 target=_blank，点一下新开标签页。"""
    page = html()
    js = script(page)
    assert "function showLightbox" in js and "function thumbWall" in js
    assert "lightbox" in css(page), "灯箱样式缺失"
    # 图片墙本身不能带 target=_blank（右键另存仍可用 href）
    body = js[js.index("function thumbWall"):js.index("// 番号详情")]
    assert 'target = "_blank"' not in body, "图片墙不该再新开标签页"
    assert 'showLightbox(full, i)' in body, "点击要进灯箱"
    # 详情 / 磁力预览两个弹层都用同一个图片墙
    detail = js[js.index("function showDetail"):js.index("// 单条磁力预览")]
    assert "thumbWall(info.previews" in detail
    preview = js[js.index("async function showMagnetPreview"):js.index("// ── 运行日志")]
    assert "thumbWall(info.screenshots" in preview


def test_archive_previews_use_r2():
    """归档详情里的预览图要读 R2；搜索预览仍走 /proxy，避免未回源时破图。"""
    js = script(html())
    detail = js[js.index("function showArchiveDetail"):js.index("// 删除归档：")]
    assert 'thumbWall(m.previews, "预览", true)' in detail
    wall = js[js.index("function thumbWall"):js.index("// 番号详情")]
    assert "r2 ? coverSrc(s)" in wall
    assert "pics\\.dmm\\.co\\.jp" in js


def test_lightbox_escape_does_not_close_parent_modal():
    """Esc 只关灯箱：父弹层的 keydown 处理要先看灯箱在不在。"""
    js = script(html())
    # 三个父弹层（番号详情 / 磁力预览 / 归档详情）都要让位给灯箱
    assert js.count("if (lightboxOpen()) return;") == 3, "三个弹层都要让位给灯箱"
    light = js[js.index("function showLightbox"):js.index("function thumbWall")]
    assert 'document.addEventListener("keydown", onKey, true)' in light, "灯箱要用捕获阶段抢 Esc"
    assert "closeLightbox();" in js[js.index("function showDetail"):js.index("async function showMagnetPreview")], \
        "关掉父弹层时要顺带收灯箱"
    # 归档详情弹层也一样
    assert "closeLightbox();" in js[js.index("function showArchiveDetail"):js.index("// 删除归档：")], \
        "关掉归档详情时也要顺带收灯箱"


# ---------------------------------------------------------------- 11. 队列不再是右侧抽屉

def test_queue_is_a_main_view_not_a_right_drawer():
    """下载队列和设置/元数据一样是主内容区视图：不再从右侧滑出。"""
    page = html()
    c = css(page)
    # 不能还有 fixed/sticky 的右侧栏与「展开宽度」那套 transitional 尺寸
    assert "position:sticky; top:0; height:100vh" not in c, "队列不该再是粘性右栏"
    assert "translateX(101%)" not in c, "队列不该再是滑出抽屉"
    # 队列容器在主内容区里，并且是 .panel 视图、默认隐藏
    m = re.search(r'<section class="panel[^"]*queuepanel" id="queue" hidden', page)
    assert m, "队列应是 panel 视图"
    js = script(page)
    body = js[js.index("function showView"):js.index("function showArchive() {")]
    assert '["queue", name === "queue"]' in body, "showView 要管队列视图"
    assert '["queuebtn", name === "queue"]' in body, "进队列时侧栏要高亮"


def test_queue_open_close_switch_views():
    js = script(html())
    body = js[js.index("function openQueue"):js.index("function syncScrim")]
    assert 'showView("queue")' in body
    assert '"archive"' in body, "关闭队列要回到归档"
    assert "localStorage" not in body, "不再记抽屉开合状态"


# ---------------------------------------------------------------- 12. 新建下载并入搜索框

def test_new_task_panel_is_gone():
    """「新建下载」与搜索框重复：侧栏入口与面板都撤掉，能力并入搜索框。"""
    page = html()
    assert 'id="new-task"' not in page, "侧栏不该再有新建下载"
    assert 'id="panel"' not in page and "dl-text" not in page, "下载面板应已移除"
    assert 'id="submit-slot"' in page, "磁力/直链提交区要顶上来"


def test_pasting_magnet_opens_submit_panel():
    js = script(html())
    assert "function queryKind" in js, "搜索框要能分辨番号 / 磁力 / 直链"
    assert "function renderSubmit" in js and "function submitDownload" in js
    assert 'magnet:\\?[^\\s"\']+' in js or "magnet:" in js
    q = js[js.index('$("q").addEventListener("input"'):]
    assert 'renderSubmit(' in q, "粘磁力要出提交区"
    key = js[js.index('$("q").addEventListener("keydown"'):]
    assert 'submitDownload(' in key, "粘磁力后回车直接提交"


def test_magnet_is_not_a_local_filter():
    """磁力/直链不是筛选词：不能拿整串 URL 去比本地文本，也别做成筛选胶囊。"""
    js = script(html())
    body = js[js.index("function matchText"):js.index("// 一个归档在某个维度上")]
    assert "queryKind(view.q)" in body, "matches 要先判断输入类型"
    filters = js[js.index("function renderActiveFilters"):js.index("function card")]
    assert 'qk.kind !== "magnet"' in filters


# ---------------------------------------------------------------- 13. 归档维护台（四块合一）

def test_maintenance_merges_into_two_tabs():
    """归档校验 / 智能整理 / 元数据维护 合到「归档维护」一个面板，两个子块。

    再砍一轮：子块从 4 个（字段与补刮 / 完整性检查 / 目录命名 / 附件同步）
    变成 2 个（元数据与完整性 / 目录命名）——关于「记录本身」的都归一块，
    关于「目录名」的归另一块。
    """
    page = html()
    assert 'id="metapanel"' in page, "维护台面板"
    assert 'id="maint-tabs"' in page
    for tab in ("meta", "name"):
        assert f'id="maint-{tab}"' in page, f"缺子块 {tab}"
        assert f'data-mtab="{tab}"' in page, f"缺子块标签 {tab}"
    # 三块内容都在维护台里
    assert 'id="norm-adopt"' in page and 'id="norm-rename"' in page
    assert 'id="verify-sum"' in page and 'id="verify-list"' in page
    assert 'id="meta-diff"' in page and 'id="meta-syncout"' in page
    # 旧的两个独立面板与侧栏项要删干净
    assert 'id="normpanel"' not in page, "智能整理不再是独立视图"
    assert 'id="healthpanel"' not in page, "归档校验不再是独立视图"
    assert 'id="norm-btn"' not in page and 'id="health-open"' not in page
    assert 'id="metatool-open"' not in page, "旧入口名应换成 maint-open"
    assert 'id="maint-open"' in page
    js = script(page)
    assert "function switchMaintTab" in js
    body = js[js.index("function showView"):js.index("function showArchive() {")]
    assert '["metapanel", name === "maint"]' in body, "showView 要管维护台视图"
    assert '"normpanel"' not in body and '"healthpanel"' not in body


def test_maintenance_entry_is_in_sidebar_nav():
    """维护是常驻视图：入口跟归档 / 队列 / 订阅 / 设置并排放在侧栏。"""
    page = html()
    assert 'id="maint-open"' in page
    side = page[page.index('class="side"'):page.index('class="rail"')]
    assert 'id="maint-open"' in side, "维护入口应在侧栏"
    for i in ("archive-open", "queuebtn", "subs-open", "settings-open", "maint-open",
              "log-open"):
        assert f'id="{i}"' in page, f"缺侧栏入口 {i}"
    assert page.count('class="it" id=') == 6, "侧栏应有 6 个入口"


def test_maintenance_tabs_keep_their_actions():
    """三块各自的动作入口都得还在（合并不是删功能）。"""
    page = html()
    js = script(page)
    assert "function loadNormPlan" in js and "function runNorm" in js
    assert "function verifyBatch" in js and "function loadDups" in js
    assert "function metaPreview" in js and "function metaSync" in js
    assert "askNormalize" not in js, "旧的一键动作应已移除"


def test_settings_has_four_tabs():
    """设置页子标签：存储 / 刮削 / 内容 / 调度。

    「归档回收」与「数据源」合成「内容」（内容从哪来、留多久）；
    「面板」那项归位到「内容」；
    原来的「下载」整组没了 —— 2026-10-25 取消本地下载，配额/重试/磁盘预留
    这些只服务本地下载的项随之删除（云添加不占本地磁盘，也没有「今日上传量」）。
    「调度」只放跨来源的全局并发上限，与存储/刮削的单项配置分开。
    """
    from app import settings as settings_mod
    groups = {spec.get("group", "其它") for spec in settings_mod.SETTINGS_SPEC.values()}
    assert groups == {"存储", "刮削", "内容", "调度"}, groups


def test_no_local_download_settings_remain():
    """只服务本地下载的设置项必须删干净 —— 留着会让用户以为还有第二条路。"""
    from app import settings as settings_mod
    for key in ("DAILY_UPLOAD_GB", "RETRIES", "RETRY_BASE_DELAY", "STALL_TIMEOUT",
                "MAGNET_TIMEOUT", "UPLOAD_CHUNK", "UPLOAD_TRANSFERS",
                "DISK_RESERVE_GB", "DISK_QUEUE_TIMEOUT", "DEFAULT_SIZE_GB"):
        assert key not in settings_mod.SETTINGS_SPEC, f"{key} 只服务本地下载，应删掉"


def test_xunlei_credentials_are_not_shown_as_settings_rows():
    """迅雷那几项凭据不在面板里出现：只能从浏览器复制，散成几个输入框
    反而容易填错 —— 有专门的粘贴框统一处理（设置 → 存储 → 迅雷登录）。"""
    from app import settings as settings_mod
    for key in ("XLPAN_CLIENT_ID", "XLPAN_TOKEN", "XLPAN_REFRESH_TOKEN",
                "XLPAN_DEVICE_ID", "XLPAN_CAPTCHA_TOKEN"):
        spec = settings_mod.SETTINGS_SPEC[key]
        assert spec.get("hidden") is True, f"{key} 应该在面板里隐藏"
    page = html()
    assert 'if (it.hidden) continue;' in page, "渲染时要跳过 hidden 的项"
    assert "it.hidden" in script(page), "分区计数也要按可见项算"


def test_xunlei_login_has_three_paste_boxes():
    """「迅雷登录」有三个独立输入框（凭据 / deviceid / captcha），并显示各项是否已配。

    之前只有一个框装所有东西，粘完不知道哪几项已经配好、还缺哪个。
    后来加了 captcha 那一格：官方只认浏览器签的那枚（带设备签名），
    程序自己签的会被判 no client info found，所以只能手工粘。
    """
    page = html()
    assert page.count('el("input", "xlp-paste")') == 3, "应有三个粘贴框"
    js = script(page)
    assert 'data-mtab' in js
    assert "XLPAN_CLIENT_ID" in js and "XLPAN_DEVICE_ID" in js, "要显示各项是否已配"
    assert "parts" in js, "状态行要带各项的配置情况"
    # 三个框分别提交，kind 区分
    assert 'kind: "cred"' in js or '"cred"' in js
    assert '"device"' in js
    assert '"captcha"' in js


def test_sidebar_has_four_entries():
    """侧栏 7 → 5 → 4：归档 / 下载队列 / 订阅 / 设置。"""
    page = html()
    for i in ("archive-open", "queuebtn", "subs-open", "settings-open"):
        assert f'id="{i}"' in page, f"缺侧栏入口 {i}"
    for gone in ("norm-btn", "health-open", "metatool-open"):
        assert f'id="{gone}"' not in page, f"旧侧栏入口 {gone} 还在"


def test_normalize_actions_live_outside_scroll_area():
    """两份清单可以很长：执行按钮要钉在面板底部，不能滚到底才点得到。"""
    page = html()
    # 动作行在 panel-body 之外（panel-body 以 </div> 收尾，脚注行在其后）
    body_start = page.index('<div class="panel-body">', page.index('id="metapanel"'))
    body_end = page.index('</div>\n    </div>', body_start)      # panel-body 的收尾
    foot = page[body_end:page.index('</section>', body_end)]
    assert 'id="norm-rename-run"' in foot, "改名按钮应在清单之外"
    assert 'id="norm-adopt-run"' in foot


# ---------------------------------------------------------------- 8. 存储后端面板

def test_settings_renders_choices_as_select():
    """存储后端 / 链接形态是枚举：必须渲染下拉，别让人手打错字。"""
    js = script(html())
    assert "Array.isArray(it.choices)" in js, "设置项要支持 choices"
    assert 'el("select"' in js, "枚举项应渲染 <select>"
    assert "select.sval" in css(html()), "下拉框也要跟着深色面板走"


def test_settings_has_storage_status_row():
    """存储分区顶部：当前后端 + 测试连接（改完地址不用等下一次上传才知道通不通）。"""
    js = script(html())
    assert "function storageStatusRow()" in js
    assert 'subsApi("/api/storage/test"' in js
    assert 'group === "存储"' in js, "存储分区要单独插一行状态 + 测试连接"


# ---------------------------------------------------------------- 9. 设置分区 tab

def test_settings_have_horizontal_tabs():
    """十来个分组平铺成一长条找起来太费劲：按功能分成横向子 tab。"""
    page = html()
    js = script(page)
    assert 'id="settings-tabs"' in page and 'role="tablist"' in page
    assert "function switchSettingsTab(" in js
    # 每个分组一个 tab，面板只显示当前分区
    assert 'tab.dataset.group = group' in js
    assert 'pane.hidden = pane.dataset.group !== name' in js
    # 标签吸顶：滚到底部改「存储」时还看得见自己在哪个分区
    assert "position:sticky" in css(page)
    assert ".settings-pane[hidden]{display:none}" in css(page)


def test_settings_tabs_mark_unsaved_groups():
    """改动可能散在别的分区：标签上要有点，否则用户不知道还剩哪几处没保存。"""
    js = script(html())
    assert "function settingsTabOf(" in js
    assert 'tab.classList.toggle("dirty"' in js
    assert ".stabs button.dirty::after" in css(html())


def test_settings_tab_survives_reload_and_arrow_keys():
    """保存后重载不该把用户弹回第一页；左右方向键能换分区。"""
    js = script(html())
    assert "if (!names.includes(settingsTab)) settingsTab = names[0]" in js
    assert 'e.key !== "ArrowRight" && e.key !== "ArrowLeft"' in js
    assert "switchSettingsTab(next.dataset.group)" in js


def test_detail_shows_path_when_no_share_link():
    """没有分享能力的后端（CloudDrive2）：详情里要显示真实路径，不是一句「无链接」。"""
    js = script(html())
    detail = js[js.index("function showArchiveDetail"):js.index("// 删除归档：")]
    assert '["云盘路径", t.path]' in detail, "详情里要显示云盘路径"
    assert "分享 ↗" in js, "非 Drive 链接不该再叫 Drive"


def test_settings_marks_unsaved_rows_and_wide_paths():
    """「N 项待保存」看不出是哪一项：改过没存的输入框自己标黄；路径类给宽框。"""
    js = script(html())
    assert 'input.classList.toggle("dirty", key in settingsDirty)' in js
    assert 'sel.classList.toggle("dirty", key in settingsDirty)' in js
    assert ".kvrow.setting .sval.dirty" in css(html())
    assert "_ROOT|_PATH|_TEMPLATE|_CA_FILE" in js, "路径/模板类字段要用宽输入框"


def test_storage_test_button_shows_elapsed():
    """CloudDrive2 的探测要问云端配额，可能几十秒：必须把秒数跑出来，否则像按钮没反应。"""
    js = script(html())
    # 递归 setTimeout：页面里只该有那两个轮询定时器（见 test_webui_backlog）
    assert "let ticking = true;" in js
    assert "测试中… ${Math.round((Date.now() - started) / 1000)}s" in js
    assert "ticking = false;" in js


def test_storage_params_are_scoped_to_backend():
    """切到 CloudDrive2 时不该还挂着 OpenList 的十来项参数（看着像切换没生效）。"""
    js = script(html())
    # 后端在 SETTINGS_SPEC 里给每项标 only，界面按它收起无关行
    assert 'row.dataset.scope = it.only' in js
    assert "function applyStorageScope()" in js
    assert 'row.hidden = row.dataset.scope !== chosen' in js
    # 换后端立刻生效，不必等保存
    assert 'if (key === "STORAGE_BACKEND") applyStorageScope()' in js
    # 保存后重载也要按已保存的后端过滤
    assert "applyStorageScope();" in js


def test_storage_panel_defaults_to_cd2_without_legacy_choices():
    """单后端页面不再呈现已删除适配器或其专属设置。"""
    js = script(html())
    assert '|| "clouddrive2"' in js
    assert "OPENLIST_" not in js
    assert 'chosen === "rclone"' not in js
    assert '"openlist"' not in js


def test_storage_status_row_marks_unsaved_backend_switch():
    """状态行要写「已保存 → 待保存」，别让人以为已经切过去了。"""
    js = script(html())
    assert "（待保存）" in js
    assert 'val.classList.toggle("dirty", chosen !== saved)' in js


def test_storage_panel_explains_host_address_rewrite():
    """容器里填宿主机 LAN 地址会被后端改写：面板要提一句，否则用户看不懂报错里的别名。"""
    js = script(html())
    assert "function storageNetNote(chosen)" in js
    assert "storageInfo.net.container" in js
    assert "storageInfo.net.alias" in js, "要写出别名具体是什么"
    assert 'chosen === "rclone"' not in js


def test_failed_jobs_can_be_removed_from_ui():
    """下载界面的失败任务以前没有任何删除入口（「清空已完成」还清不掉库里的记录）。"""
    page = html()
    js = script(page)
    # 每张已结束的卡片自带「删记录」，并走 /api/job/delete
    assert 'const DONE_STAGES = new Set(["done", "failed", "cancelled"])' in js
    assert 'el("button", "jstop", "删记录")' in js
    assert '"/api/job/delete"' in js
    # 队列头部多一个「清空失败」，且清理结果要说出来（以前静默）
    assert 'id="queue-clear-failed"' in page
    assert "async function clearJobs(" in js
    assert "已清理 ${d.count" in js
    # 提示落在队列自己那行：全局状态行每 30 秒会被覆盖，结果会一闪就没
    assert 'id="queue-flash"' in page and "function queueFlash(" in js


# ---------------------------------------------------------------- 10. 媒体墙已移除

def test_home_has_no_media_wall():
    """首页媒体墙于 2026-10-25 移除：只展示已归档资源。"""
    page = html()
    js = script(page)
    assert 'id="wall"' not in page
    assert 'id="wall-grid"' not in page
    assert "async function loadWall(" not in js
    assert "wallState" not in js
    assert "function wallBatch()" not in js and "function drainWall()" not in js
    # 归档列表还在
    assert 'id="feed"' in page


def test_archive_cards_fall_back_to_cover_url():
    """MetaTube/FC2 元数据只写 cover_url，卡片不能因为没 cover 就显示无封面。"""
    js = script(html())
    assert 'const coverUrl = m.cover || m.cover_url || ""' in js
    assert "img.src = coverSrc(coverUrl)" in js


def test_wall_cards_still_used_by_keyword_search():
    """封面卡片样式还在：关键词搜索（/api/find）复用同一套。"""
    page = html()
    js = script(page)
    assert "function wallCard(" in js
    assert "function coverSrc(u)" in js
    assert "img.src = coverSrc(item.cover)" in js
    assert "https://covers.master.us.kg/javbus/www.javbus.com" in js
    # 图床偶发 502：先重试一次再认成无封面
    assert "img.dataset.retried" in js
    # 已归档的给绿标
    assert 'el("span", "wall-owned", "已归档")' in js


def test_home_archive_renders_in_pages():
    """首页一次只挂 12 张卡，滑到底再追加，避免整库图片一起请求。"""
    page = html()
    js = script(page)
    assert 'id="feed-more"' in page
    assert "const ARCHIVE_PAGE = 12;" in js
    assert "const tasks = all.slice(0, feedLimit);" in js
    assert 'feedScroll.addEventListener("scroll"' in js


def test_home_settings_show_image_cache_row():
    """图片缓存占了多少、在哪、能清空 —— 缓存是派生数据，敢给直连按钮。"""
    js = script(html())
    assert "function imageCacheRow()" in js
    assert 'subsApi("/api/images/clear", {confirm: true})' in js
    assert 'if (group === "内容") pane.append(imageCacheRow());' in js
    assert "function mbText(" in js


def test_search_box_keyword_enter_searches():
    """输入 MIMK 回车以前什么都不发生（看着像搜索框坏了）：现在按关键词找片。"""
    page = html()
    js = script(page)
    assert 'id="find-slot"' in page
    assert "async function searchKeyword(" in js
    assert '"/api/find?q="' in js
    # 番号仍走精确磁力搜索，其余非空输入走关键词搜索
    assert "searchResources(q.code)" in js and "searchKeyword(text)" in js
    # 点结果卡 = 切到精确番号
    assert "closeFind();" in js


def test_wall_badge_falls_back_to_rating():
    """javdb 的第一条标签是评分（★4.29）：没有高清/字幕标记时把评分露出来。"""
    js = script(html())
    assert '|| tags.find(t => t.startsWith("★"))' in js


def test_render_queue_block_removes_rebuilt_node():
    """内容变了要先把旧节点摘掉：否则同一 key 覆盖映射，旧节点留在 DOM 里成残影。"""
    js = script(html())
    body = js[js.index("function renderQueueBlock"):js.index("async function loadJobs")]
    assert "if (old) old.node.remove();" in body
    assert 'key.startsWith(scope)' in body, "清理必须按区限定，否则两次渲染互相删"


# ---------------------------------------------------------------- 11. 云盘归档

def test_cloud_ingest_has_status_row_and_stage():
    """云添加依赖很硬（CD2 的离线能力），面板要先把「能不能用」摆出来。"""
    page = html()
    js = script(page)
    assert 'if (group === "存储") pane.append(cloudStatusRow());' in js
    assert "function cloudStatusRow()" in js
    # 必须是 GET（subsApi 传 body 会变成 POST，而 capability 只挂在 GET 上）
    assert 'subsApi("/api/cloud/capability")' in js
    assert 'subsApi("/api/cloud/capability", {})' not in js
    # 队列里要有「云端落地中」这个阶段
    assert 'cloud: "云端落地中"' in js
    assert '"cloud", "deferred"]' in js, "云端任务也要能停止（只是不再等）"
    # 如实说明没有进度接口
    assert "不提供离线任务状态" in js


def test_candidate_row_shows_zero_seeders():
    """候选行上 0 种子的要**显示出来**并标红 —— 之前 `if (seed > 0)` 不显示。

    迅雷云盘解析 0 种子的种子会回「解析失败」（2026-10-24 实测 MIMK-267），
    用户看不出哪条能下就会误选。
    """
    js = script(html())
    body = js[js.index("const list = el(\"div\", \"res-list\");"):
             js.index("slot.append(list);")]
    assert "if (seed > 0)" in body, "有种子的分支要保留"
    assert "种子 0" in body, "0 种子必须显式提示"
    assert "dead" in body, "0 种子的行要加标记类"
    assert "var(--red)" in html(), "dead 样式要用红色"


def test_candidate_list_has_sort_control():
    """候选列表要有排序下拉（推荐 / 种子数 / 体积）。"""
    js = script(html())
    assert "RES_SORTS" in js, "要有排序定义"
    assert "sortCandidates" in js, "要有排序函数"
    assert "res-sort" in js, "要有排序控件的样式/类名"
    # 0 种子的必须永远垫底（三种排序都一样）—— 靠「先分组再各组内排」实现：
    # 混在一个比较器里排不出来（体积排序时 5.24GB 的死种会压过 2.13GB 的活种）。
    assert "isDead" in js
    assert "splitDead" in js
    assert "[...live, ...dead]" in js, "活种在前、死种在后"


def test_candidate_sort_is_re_renderable():
    """改排序要重画列表（不是只画一次）。"""
    js = script(html())
    assert "renderCandidates" in js
    assert "renderCandidates(items, got, info)" in js, "改排序后要重画"


def test_log_view_is_wired_and_polls_only_while_visible():
    """运行日志：侧栏入口 + 面板 + /api/logs 轮询，切走必须停。"""
    page = html()
    js = script(page)
    for token in ('id="log-open"', 'id="logpanel"', 'id="log-list"', 'id="log-q"'):
        assert token in page, f"缺 {token}"
    assert "/api/logs" in js
    assert '$("log-open").addEventListener("click"' in js, "侧栏入口要真的能点开"
    assert 'if (name === "logs") startLogPoll(); else stopLogPoll();' in js
    assert '"logs"' in js, "路由白名单要加 logs"
    assert "xunlei" not in page.lower(), "迅雷面板的 UI 残留必须清干净"
    assert "迅雷面板" not in page


def test_search_results_have_dedicated_view():
    """搜索结果不再挤在归档首页：输入即切到 #/search，返回归档恢复原筛选。"""
    page = html()
    js = script(page)
    assert 'id="search-back"' in page
    assert 'id="resultbar"' in page
    assert "function syncSearchRoute(" in js
    assert 'navigate("search"' in js
    assert 'const isList = isArchive || name === "search";' in js
    assert "filter(searchMode ? searchMatches : matches)" in js
    assert 'if (currentView !== "search") showView("search");' in js
    assert 'if (currentView === "search") {' in js
