"""golive.inject.editor — online inline-editor layer (M3).

Injects a <script id="golive-inline-editor"> into published HTML when a
site has editing enabled (``golive publish --enable-editor``). The UI
follows the classic inline-editor pattern:

  * floating ✏️ button (bottom-right) enters edit mode
  * all text nodes become contenteditable with dashed highlight
  * toolbar (top-right): 💾 save / ✕ cancel; Esc exits
  * status toast for progress / errors
  * unsaved-changes guard on page unload

Save channel (OSS — replaces the intranet relay chain):
  PUT {serve_base}/api/sites/<slug>/content
  Headers: Authorization: Bearer <editor_token>
           X-Editor-User: <email>
Credentials come from URL params ``?editor_token=xxx&editor_user=you@x.com``
(kept in sessionStorage so they survive the post-save reload) or from an
OIDC session cookie when the server runs with auth.provider=oidc.

Image upload: POST {serve_base}/api/sites/<slug>/upload (only when the
server has an ImageUploader configured; otherwise images stay inline).

Conditional saves reject stale content revisions. Snapshots preserve successful
writes; conflicting local drafts stay in the browser for comparison.
"""

from __future__ import annotations

import re
from datetime import datetime

from golive.inject import layer_attrs
from golive.inject._escape import _json_for_script, _safe_comment

EDITOR_SCRIPT_ID = "golive-inline-editor"

_MESSAGES = {
    "en": {
        "edit": "Edit this page", "cancel": "✕ Cancel", "image": "🖼 Image",
        "upload_hint": "Upload an image at the cursor", "save": "💾 Save",
        "edit_ready": "✏️ Editing enabled. Click text to change it.",
        "unsaved_leave": "You have unsaved changes. Leave this page?",
        "unsaved_exit": "You have unsaved changes. Exit editing?",
        "image_large": "❌ Image too large (>8MB)", "uploading": "⏳ Uploading image…",
        "uploaded": "✅ Image uploaded", "inlined": "✅ Image kept inline (no image host configured)",
        "upload_failed": "❌ Image upload failed: {error}",
        "conflict_title": "Someone else updated this page. Your draft is not saved.",
        "local_draft": "Local draft (copy to keep)", "server_content": "Latest server content",
        "loading": "Loading…", "keep_draft": "Keep my draft",
        "reload": "Discard draft and reload",
        "confirm_reload": "Discard your local draft? Copy any changes you want to keep first.",
        "read_failed": "Could not read the latest content: {error}",
        "revision_missing": "❌ Content revision missing. Copy your draft, then reload this page.",
        "saved_warnings": "Saved with {count} scan warning(s). Review the content before sharing.",
        "saving": "⏳ Saving…", "saved": "✅ Saved (snapshot {snapshot}). Reloading…",
        "save_failed": "❌ Save failed: {error}",
        "conflict_error": "Content changed. Compare the latest version before retrying.",
    },
    "zh": {
        "edit": "编辑此页面", "cancel": "✕ 取消", "image": "🖼 图片",
        "upload_hint": "在光标位置上传图片", "save": "💾 保存",
        "edit_ready": "✏️ 编辑模式已开启，点击文字即可修改",
        "unsaved_leave": "有未保存的修改，确定离开？", "unsaved_exit": "有未保存的修改，确定退出编辑？",
        "image_large": "❌ 图片过大（>8MB）", "uploading": "⏳ 正在上传图片…",
        "uploaded": "✅ 图片已上传", "inlined": "✅ 图片已内联（未配置图床）",
        "upload_failed": "❌ 图片上传失败：{error}",
        "conflict_title": "内容已被其他编辑者更新，草稿尚未保存",
        "local_draft": "本地草稿（可复制保留）", "server_content": "服务器最新内容",
        "loading": "正在读取…", "keep_draft": "继续保留草稿", "reload": "放弃草稿并重新加载",
        "confirm_reload": "确定放弃本地草稿？请先复制需要保留的内容。",
        "read_failed": "读取失败：{error}",
        "revision_missing": "❌ 缺少内容版本，请复制保留草稿后重新加载页面",
        "saved_warnings": "已保存，有 {count} 条扫描提醒。分享前请核对内容。",
        "saving": "⏳ 保存中…", "saved": "✅ 已保存（快照 {snapshot}），即将刷新…",
        "save_failed": "❌ 保存失败：{error}",
        "conflict_error": "内容已变更，请比较最新版本后再重试。",
    },
}

_JS_TEMPLATE = r"""
/* golive inline editor — generated {generated_at} */
(function () {{
  'use strict';

  var CFG = {{
    slug      : {slug_json},
    siteName  : {site_name_json},
    apiBase   : {api_base_json},   /* '' = same origin */
  }};

  var TOKEN_KEY = '__golive_editor_token__';
  var USER_KEY  = '__golive_editor_user__';
  var MESSAGES = {messages_json};

  function _language() {{
    // Explicit admin preference wins; otherwise follow the page, then browser.
    // Storage may be unavailable on restricted/static origins.
    try {{
      var preferred = localStorage.getItem('golive_admin_lang');
      if (preferred === 'en' || preferred === 'zh') return preferred;
    }} catch (e) {{}}
    var hint = (document.documentElement.getAttribute('lang') || '').trim();
    if (!hint) hint = navigator.language || navigator.userLanguage || 'en';
    return /^zh/i.test(hint) ? 'zh' : 'en';
  }}

  function _t(key, values) {{
    var text = MESSAGES[_language()][key] || MESSAGES.en[key] || key;
    Object.keys(values || {{}}).forEach(function (name) {{
      text = text.split('{{' + name + '}}').join(String(values[name]));
    }});
    return text;
  }}

  /* pick up ?editor_token= & ?editor_user= once, stash in sessionStorage */
  (function _grabParams() {{
    try {{
      var p = new URLSearchParams(location.search);
      var t = p.get('editor_token');
      var u = p.get('editor_user');
      if (t) sessionStorage.setItem(TOKEN_KEY, t);
      if (u) sessionStorage.setItem(USER_KEY, u);
      if (t || u) {{
        p.delete('editor_token'); p.delete('editor_user');
        var qs = p.toString();
        history.replaceState(null, '',
          location.pathname + (qs ? '?' + qs : '') + location.hash);
      }}
    }} catch (e) {{}}
  }})();

  function _token() {{ try {{ return sessionStorage.getItem(TOKEN_KEY) || ''; }} catch (e) {{ return ''; }} }}
  function _user()  {{ try {{ return sessionStorage.getItem(USER_KEY)  || ''; }} catch (e) {{ return ''; }} }}

  var _editableEls = [];
  var _dirty = false;
  var _saving = false;
  var _revisionNode = document.getElementById('__golive_revision__');
  var _revision = _revisionNode ? '"' + _revisionNode.content + '"' : '';

  /* ── styles ── */
  var _css = [
    '#__golive_editor_fab__{{position:fixed;bottom:24px;right:24px;z-index:99998;',
    'width:44px;height:44px;border-radius:50%;border:none;cursor:pointer;',
    'background:#1f6feb;color:#fff;font-size:20px;line-height:44px;text-align:center;',
    'box-shadow:0 4px 12px rgba(31,111,235,.4);padding:0}}',
    '#__golive_editor_toolbar__{{position:fixed;top:24px;right:24px;z-index:99998;',
    'display:none;gap:8px;align-items:center}}',
    '.golive-editor-btn{{height:36px;padding:0 16px;border-radius:18px;border:none;',
    'cursor:pointer;font-size:13px;font-weight:500;white-space:nowrap;',
    'font-family:system-ui,sans-serif;transition:opacity .15s}}',
    '.golive-editor-btn:hover{{opacity:.85}}',
    '.golive-editor-btn:disabled{{opacity:.6;cursor:not-allowed}}',
    '#__golive_editor_save__{{background:#1f6feb;color:#fff;',
    'box-shadow:0 4px 12px rgba(31,111,235,.4)}}',
    '#__golive_editor_cancel__{{background:#fff;color:#555;',
    'box-shadow:0 2px 8px rgba(0,0,0,.15)}}',
    '#__golive_editor_status__{{position:fixed;top:72px;left:50%;',
    'transform:translateX(-50%);max-width:min(520px,calc(100vw - 48px));',
    'z-index:99999;padding:8px 14px;border-radius:8px;font-size:13px;',
    'font-family:system-ui,sans-serif;pointer-events:none;opacity:0;',
    'transition:opacity .2s;line-height:1.5;text-align:center;',
    'box-shadow:0 4px 16px rgba(0,0,0,.25);white-space:pre-wrap}}',
    '#__golive_editor_status__.ok{{background:rgba(22,163,74,.92);color:#fff}}',
    '#__golive_editor_status__.err{{background:rgba(220,38,38,.92);color:#fff}}',
    '#__golive_editor_status__.info{{background:rgba(30,30,30,.88);color:#fff}}',
    'body.golive-edit-mode [contenteditable="true"]{{',
    'outline:1.5px dashed rgba(31,111,235,.45)!important;border-radius:3px;cursor:text}}',
    'body.golive-edit-mode [contenteditable="true"]:focus{{',
    'outline:2px solid #1f6feb!important;background:rgba(31,111,235,.05)!important}}',
  ].join('');

  var EDITOR_IDS = ['__golive_editor_fab__', '__golive_editor_toolbar__',
                    '__golive_editor_status__', '__golive_editor_style__',
                    '__golive_editor_img__', '__golive_editor_file__',
                    '__golive_editor_cancel__', '__golive_editor_save__',
                    '__golive_revision__', '__golive_editor_compare__',
                    'golive-inline-editor'];

  /* ── UI construction ── */
  function _buildUI() {{
    if (document.getElementById('__golive_editor_fab__')) return;
    var style = document.createElement('style');
    style.id = '__golive_editor_style__';
    style.textContent = _css;
    document.head.appendChild(style);

    var fab = document.createElement('button');
    fab.id = '__golive_editor_fab__';
    fab.title = _t('edit');
    fab.textContent = '✏️';
    fab.onclick = _enterEditMode;
    document.body.appendChild(fab);

    var bar = document.createElement('div');
    bar.id = '__golive_editor_toolbar__';
    var cancel = document.createElement('button');
    cancel.id = '__golive_editor_cancel__';
    cancel.className = 'golive-editor-btn';
    cancel.textContent = _t('cancel');
    cancel.onclick = _exitEditMode;
    var img = document.createElement('button');
    img.id = '__golive_editor_img__';
    img.className = 'golive-editor-btn';
    img.textContent = _t('image');
    img.title = _t('upload_hint');
    img.onclick = _pickImage;
    var save = document.createElement('button');
    save.id = '__golive_editor_save__';
    save.className = 'golive-editor-btn';
    save.textContent = _t('save');
    save.onclick = _save;
    bar.appendChild(cancel);
    bar.appendChild(img);
    bar.appendChild(save);
    document.body.appendChild(bar);

    var fileInput = document.createElement('input');
    fileInput.id = '__golive_editor_file__';
    fileInput.type = 'file';
    fileInput.accept = 'image/*';
    fileInput.style.display = 'none';
    fileInput.onchange = _onFilePicked;
    document.body.appendChild(fileInput);

    var status = document.createElement('div');
    status.id = '__golive_editor_status__';
    document.body.appendChild(status);
  }}

  function _showStatus(msg, kind, ms) {{
    var el = document.getElementById('__golive_editor_status__');
    if (!el) return;
    el.textContent = msg;
    el.className = kind || 'info';
    el.style.opacity = '1';
    clearTimeout(el.__t);
    if (ms) el.__t = setTimeout(function () {{ el.style.opacity = '0'; }}, ms);
  }}

  /* ── editable collection ── */
  var TEXT_TAGS = 'h1,h2,h3,h4,h5,h6,p,li,td,th,span,a,button,label,figcaption,blockquote,dt,dd,caption,small,strong,em,b,i';
  function _collectEditables() {{
    _editableEls = [];
    var nodes = document.querySelectorAll(TEXT_TAGS);
    for (var i = 0; i < nodes.length; i++) {{
      var el = nodes[i];
      if (EDITOR_IDS.indexOf(el.id) !== -1) continue;
      if (el.closest && el.closest('#__golive_editor_toolbar__')) continue;
      /* leaf-ish nodes with direct text only */
      var hasText = false;
      for (var j = 0; j < el.childNodes.length; j++) {{
        var n = el.childNodes[j];
        if (n.nodeType === 3 && n.textContent.trim()) {{ hasText = true; break; }}
      }}
      if (hasText) _editableEls.push(el);
    }}
  }}

  function _enterEditMode() {{
    _buildUI();
    document.getElementById('__golive_editor_fab__').style.display = 'none';
    document.getElementById('__golive_editor_toolbar__').style.display = 'flex';
    document.body.classList.add('golive-edit-mode');
    _collectEditables();
    _editableEls.forEach(function (el) {{
      el.setAttribute('contenteditable', 'true');
      el.setAttribute('spellcheck', 'false');
      el.addEventListener('input', _markDirty);
    }});
    document.addEventListener('keydown', _onKey);
    window.addEventListener('beforeunload', _unloadGuard);
    _showStatus(_t('edit_ready'), 'info', 3000);
  }}

  function _markDirty() {{ _dirty = true; }}

  function _unloadGuard(e) {{
    if (_dirty && !_saving) {{
      e.preventDefault();
      e.returnValue = _t('unsaved_leave');
      return e.returnValue;
    }}
  }}

  function _onKey(e) {{ if (e.key === 'Escape') _exitEditMode(); }}

  function _exitEditMode() {{
    if (_dirty && !confirm(_t('unsaved_exit'))) return;
    document.body.classList.remove('golive-edit-mode');
    _editableEls.forEach(function (el) {{
      el.removeAttribute('contenteditable');
      el.removeAttribute('spellcheck');
      el.removeEventListener('input', _markDirty);
    }});
    _editableEls = [];
    _dirty = false;
    var bar = document.getElementById('__golive_editor_toolbar__');
    if (bar) bar.style.display = 'none';
    var fab = document.getElementById('__golive_editor_fab__');
    if (fab) fab.style.display = '';
    document.removeEventListener('keydown', _onKey);
    window.removeEventListener('beforeunload', _unloadGuard);
  }}

  /* ── serialization: strip editor artifacts ── */
  /* ── image upload ── */
  var _lastRange = null;
  function _rememberSelection() {{
    try {{
      var sel = window.getSelection();
      if (sel && sel.rangeCount) _lastRange = sel.getRangeAt(0).cloneRange();
    }} catch (e) {{}}
  }}
  function _pickImage() {{
    _rememberSelection();
    var f = document.getElementById('__golive_editor_file__');
    if (f) f.click();
  }}
  function _insertImgNode(url) {{
    var img = document.createElement('img');
    img.src = url;
    img.style.maxWidth = '100%';
    try {{
      if (_lastRange) {{
        _lastRange.collapse(false);
        _lastRange.insertNode(img);
      }} else {{
        (document.querySelector('main') || document.body).appendChild(img);
      }}
    }} catch (e) {{
      document.body.appendChild(img);
    }}
    _markDirty();
  }}
  function _fileToDataURL(file) {{
    return new Promise(function (resolve, reject) {{
      var fr = new FileReader();
      fr.onload = function () {{ resolve(fr.result); }};
      fr.onerror = reject;
      fr.readAsDataURL(file);
    }});
  }}
  function _onFilePicked(ev) {{
    var file = (ev.target.files && ev.target.files.length) ? ev.target.files[0] : null;
    ev.target.value = '';   /* allow re-picking the same file */
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) {{
      _showStatus(_t('image_large'), 'err', 5000); return;
    }}
    _showStatus(_t('uploading'), 'info', 0);
    var url = (CFG.apiBase || '') + '/api/sites/'
              + encodeURIComponent(CFG.slug) + '/upload';
    fetch(url, {{
      method: 'POST',
      credentials: 'include',
      headers: {{
        'Authorization': 'Bearer ' + _token(),
        'X-Editor-User': _user(),
        'X-Filename': file.name || 'image.png',
        'Content-Type': file.type || 'application/octet-stream',
      }},
      body: file,
    }})
    .then(function (r) {{
      return r.json().catch(function () {{ return {{}}; }}).then(function (j) {{
        if (r.ok && j.url) return j.url;
        if (r.status === 501) return null;   /* no uploader -> inline */
        throw new Error(j.error || ('HTTP ' + r.status));
      }});
    }})
    .then(function (remoteUrl) {{
      if (remoteUrl) {{
        _insertImgNode(remoteUrl);
        _showStatus(_t('uploaded'), 'ok', 2500);
      }} else {{
        return _fileToDataURL(file).then(function (dataUrl) {{
          _insertImgNode(dataUrl);
          _showStatus(_t('inlined'), 'ok', 3000);
        }});
      }}
    }})
    .catch(function (e) {{
      _showStatus(_t('upload_failed', {{error: e.message}}), 'err', 6000);
    }});
  }}

  function _getCleanHTML() {{
    var clone = document.documentElement.cloneNode(true);
    ['contenteditable', 'spellcheck'].forEach(function (attr) {{
      var els = clone.querySelectorAll('[' + attr + ']');
      for (var i = 0; i < els.length; i++) els[i].removeAttribute(attr);
    }});
    EDITOR_IDS.forEach(function (id) {{
      var el = clone.querySelector('#' + id);
      if (el && el.parentNode) el.parentNode.removeChild(el);
    }});
    var wm = clone.querySelector('#__golive_watermark__');
    if (wm && wm.parentNode) wm.parentNode.removeChild(wm);
    var body = clone.querySelector('body');
    if (body) body.classList.remove('golive-edit-mode');
    return '<!DOCTYPE html>\n' + clone.outerHTML;
  }}

  /* ── save ── */
  function _compareConflict(localHTML, url) {{
    var old = document.getElementById('__golive_editor_compare__');
    if (old) old.remove();
    var panel = document.createElement('dialog');
    panel.id = '__golive_editor_compare__';
    panel.style.cssText = 'box-sizing:border-box;width:90vw;max-width:1000px;max-height:85vh;z-index:100000;padding:20px;border:1px solid #bbb;border-radius:12px;background:white;color:#222;font:14px system-ui,sans-serif';
    var title = document.createElement('h2');
    title.id = '__golive_conflict_title__'; panel.setAttribute('aria-labelledby', title.id);
    title.textContent = _t('conflict_title');
    panel.appendChild(title);
    function area(label, value) {{
      var heading = document.createElement('p'); heading.textContent = label;
      var text = document.createElement('textarea'); text.readOnly = true;
      text.setAttribute('aria-label', label);
      text.style.cssText = 'width:100%;height:22vh'; text.value = value;
      panel.appendChild(heading); panel.appendChild(text); return text;
    }}
    area(_t('local_draft'), localHTML);
    var latest = area(_t('server_content'), _t('loading'));
    var close = document.createElement('button'); close.textContent = _t('keep_draft');
    close.onclick = function () {{ panel.close(); }}; panel.appendChild(close);
    var reload = document.createElement('button'); reload.textContent = _t('reload');
    reload.onclick = function () {{
      if (confirm(_t('confirm_reload'))) {{
        _dirty = false; location.reload();
      }}
    }};
    [close, reload].forEach(function (button) {{
      button.type = 'button'; button.style.cssText = 'padding:8px 12px;margin:8px 8px 0 0;cursor:pointer';
    }});
    panel.appendChild(reload); document.body.appendChild(panel); panel.showModal(); close.focus();
    fetch(url, {{credentials: 'include', cache: 'no-store', headers: {{
      'Authorization': 'Bearer ' + _token(), 'X-Editor-User': _user()
    }}}}).then(function (r) {{
      if (!r.ok) throw new Error('HTTP ' + r.status); return r.json();
    }}).then(function (j) {{
      var parsed = new DOMParser().parseFromString(j.html, 'text/html');
      var script = parsed.getElementById('golive-inline-editor'); if (script) script.remove();
      latest.value = '<!DOCTYPE html>\n' + parsed.documentElement.outerHTML;
    }}).catch(function (e) {{
      latest.value = _t('read_failed', {{error: e.message}});
    }});
  }}

  function _save() {{
    if (_saving) return;
    var token = _token();
    var user = _user();
    if (!_revision) {{
      _showStatus(_t('revision_missing'), 'err', 0);
      return;
    }}
    _saving = true;
    var btn = document.getElementById('__golive_editor_save__');
    btn.disabled = true;
    btn.textContent = _t('saving');
    _showStatus(_t('saving'), 'info', 0);

    var html = _getCleanHTML();
    var url = (CFG.apiBase || '') + '/api/sites/'
              + encodeURIComponent(CFG.slug) + '/content';
    fetch(url, {{
      method: 'PUT',
      credentials: 'include',
      headers: {{
        'Content-Type': 'text/html; charset=utf-8',
        'Authorization': 'Bearer ' + token,
        'X-Editor-User': user,
        'If-Match': _revision,
      }},
      body: html,
    }})
    .then(function (r) {{
      return r.json().catch(function () {{ return {{}}; }}).then(function (j) {{
        if (r.status === 409 && j.code === 'edit_conflict') {{
          _compareConflict(html, url);
          throw new Error(_t('conflict_error'));
        }}
        if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
        return j;
      }});
    }})
    .then(function (j) {{
      _dirty = false;
      var notice = j.warnings > 0
        ? _t('saved_warnings', {{count: j.warnings}})
        : _t('saved', {{snapshot: j.snapshot_id || '-'}});
      var delay = j.warnings > 0 ? 4000 : 1200;
      _showStatus(notice, 'ok', delay);
      setTimeout(function () {{ location.reload(); }}, delay);
    }})
    .catch(function (e) {{
      _saving = false;
      btn.disabled = false;
      btn.textContent = _t('save');
      _showStatus(_t('save_failed', {{error: e.message}}), 'err', 8000);
    }});
  }}

  /* ── boot ── */
  function _init() {{
    _buildUI();
    try {{
      if (new URLSearchParams(location.search).get('edit') === '1') _enterEditMode();
    }} catch (e) {{}}
  }}
  if (document.readyState === 'loading') {{
    document.addEventListener('DOMContentLoaded', _init);
  }} else {{
    _init();
  }}
}})();
"""


def generate_js(slug: str, site_name: str = "", api_base: str = "") -> str:
    """Build the injectable editor <script> tag."""
    js_code = _JS_TEMPLATE.format(
        generated_at=_safe_comment(datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        slug_json=_json_for_script(slug),
        site_name_json=_json_for_script(site_name or ""),
        api_base_json=_json_for_script(api_base.rstrip("/") if api_base else ""),
        messages_json=_json_for_script(_MESSAGES),
    )
    return (f'<script id="{EDITOR_SCRIPT_ID}" {layer_attrs("editor")}>'
            f'\n{js_code}\n</script>')


def remove_from_html(html: str) -> str:
    """Strip any previous editor script (idempotent injection)."""
    return re.sub(
        r'\s*<script[^>]+id=["\']' + re.escape(EDITOR_SCRIPT_ID)
        + r'["\'][^>]*>.*?</script>',
        "", html, flags=re.DOTALL | re.IGNORECASE)


def has_editor(html: str) -> bool:
    return bool(re.search(
        r'<script[^>]+id=["\']' + re.escape(EDITOR_SCRIPT_ID) + r'["\']',
        html, re.IGNORECASE))


def inject_into_html(html: str, slug: str, site_name: str = "",
                     api_base: str = "") -> str:
    """Idempotently inject the editor layer before </body>."""
    script_tag = generate_js(slug, site_name=site_name, api_base=api_base)
    html = remove_from_html(html)
    if re.search(r"</body>", html, re.IGNORECASE):
        return re.sub(r"</body>", lambda m: script_tag + "\n" + m.group(0),
                      html, count=1, flags=re.IGNORECASE)
    return html + "\n" + script_tag
