export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  function fmtSec(sec) {
    const n = Math.max(0, Math.round(Number(sec || 0)));
    const h = Math.floor(n / 3600);
    const m = Math.floor((n % 3600) / 60);
    const s = n % 60;
    const pad = (x) => String(x).padStart(2, "0");
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  async function fetchBlobUrlWithAuth(url) {
    const token = localStorage.getItem("worklog_access_token") || "";
    const resp = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) throw new Error(`音频加载失败 (${resp.status})`);
    const blob = await resp.blob();
    return URL.createObjectURL(blob);
  }

  async function renderPage(container) {
    let activeTab = "audio";
    let selectedFile = null;
    let currentItem = null;
    let historyItems = [];
    const selectedHistIds = new Set();
    let defaultTarget = "record";
    let mediaRecorder = null;
    let recordedChunks = [];
    let recTimer = null;
    let recSeconds = 0;
    let speechRec = null;
    let currentAudioObjUrl = "";

    function revokeAudioUrl() {
      if (currentAudioObjUrl) {
        URL.revokeObjectURL(currentAudioObjUrl);
        currentAudioObjUrl = "";
      }
    }

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🎙️ 音频与会议录音转写</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">实时录音听写 · Whisper 兼容 STT 转写 · SRT/VTT/LRC 字幕解析 · AI 纪要整理与会议提取联动</div>
        </div>
        <button type="button" class="btn btn-sm" id="aud-settings-btn">⚙️ 语音接口与参数</button>
      </div>

      <div class="aud-tabs" id="aud-tabs">
        <button type="button" class="aud-tab active" data-tab="audio">🎧 录音与音频转写</button>
        <button type="button" class="aud-tab" data-tab="subtitle">📝 字幕 / 逐字稿整理</button>
      </div>

      <div class="aud-workspace">
        <div class="card">
          <div id="aud-pane-audio">
            <h3 class="card-title">1. 录制或上传会议音频</h3>
            <div class="aud-rec-bar">
              <span class="aud-rec-dot" id="aud-rec-dot"></span>
              <span id="aud-rec-status" style="font-size:13px;flex:1">准备就绪（支持浏览器实时录音与同步听写）</span>
              <span id="aud-rec-clock" style="font-family:monospace;font-size:13px">00:00</span>
              <button type="button" class="btn btn-sm btn-primary" id="aud-rec-start">● 开始录音</button>
              <button type="button" class="btn btn-sm hidden" id="aud-rec-stop">■ 停止并载入</button>
            </div>
            <div class="aud-dropzone" id="aud-dropzone">
              <div style="font-size:24px;margin-bottom:4px">🔊</div>
              <div id="aud-file-label" style="font-size:13px;font-weight:500">点击或拖拽音频文件到此（MP3 / WAV / M4A / WebM / OGG / FLAC）</div>
              <input id="aud-file-input" type="file" accept=".wav,.mp3,.m4a,.webm,.ogg,.flac,.aac,audio/*" style="display:none" />
            </div>
            <div class="aud-title-row">
              <div class="form-group">
                <label class="form-label">记录标题</label>
                <input id="aud-audio-title" class="input" placeholder="例如：周例会核心讨论录音" />
              </div>
              <div class="form-group">
                <label class="form-label">语种提示</label>
                <select id="aud-lang" class="select">
                  <option value="zh">中文 (zh)</option>
                  <option value="en">英文 (en)</option>
                  <option value="auto">自动识别</option>
                </select>
              </div>
            </div>
            <div class="form-group">
              <label class="form-label">实时口述文本 / 补充备忘（可选，无 Whisper API 时自动采用）</label>
              <textarea id="aud-live-text" class="textarea" rows="3" placeholder="录音时浏览器支持 Web Speech API 将自动填入实时文字，也可手动补充…"></textarea>
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
              <label style="font-size:13px;display:flex;align-items:center;gap:6px"><input type="checkbox" id="aud-audio-refine" checked /> 自动结构化提取要点与待办</label>
              <button type="button" class="btn btn-primary" id="aud-submit-audio">🚀 上传并转写整理</button>
            </div>
          </div>

          <div id="aud-pane-subtitle" class="hidden">
            <h3 class="card-title">1. 导入或粘贴字幕 / 逐字稿</h3>
            <div class="form-group">
              <label class="form-label">纪要标题</label>
              <input id="aud-sub-title" class="input" placeholder="例如：客户沟通会字幕整理" />
            </div>
            <div class="form-group">
              <label class="form-label">选择字幕文件 (.srt / .vtt / .lrc / .txt，可选)</label>
              <input id="aud-sub-file" type="file" accept=".srt,.vtt,.lrc,.txt" class="input" />
            </div>
            <div class="form-group">
              <label class="form-label">或直接粘贴字幕 / 会议逐字稿原文</label>
              <textarea id="aud-sub-text" class="textarea" rows="7" placeholder="示例：\n00:00:01,000 --> 00:00:04,000\n张伟: 决定本周五上线多模态生态插件…"></textarea>
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
              <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
                <button type="button" class="btn btn-sm" id="aud-fill-sample">填入示例字幕</button>
                <label style="font-size:13px;display:flex;align-items:center;gap:6px"><input type="checkbox" id="aud-sub-refine" checked /> 智能提取要点与待办</label>
              </div>
              <button type="button" class="btn btn-primary" id="aud-submit-sub">✨ 解析并整理</button>
            </div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>2. 转写结果、校对与归档</span>
            <span id="aud-result-badge" class="badge">等待处理</span>
          </h3>
          <div id="aud-player-wrap" class="hidden" style="margin-bottom:10px">
            <audio id="aud-player" controls style="width:100%"></audio>
          </div>
          <div id="aud-segments-wrap" class="aud-segments hidden"></div>
          <div class="form-group">
            <label class="form-label">归档标题</label>
            <input id="aud-out-title" class="input" placeholder="转写整理标题…" />
          </div>
          <div class="form-group">
            <label class="form-label">整理正文（可自由编辑，支持 Markdown）</label>
            <textarea id="aud-out-md" class="textarea" rows="10" placeholder="转写或解析结果将显示在此…"></textarea>
          </div>
          <div class="form-group">
            <label class="form-label">标签（逗号分隔）</label>
            <input id="aud-out-tags" class="input" value="音频转写" />
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:8px;justify-content:space-between;align-items:center">
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" id="aud-re-refine">🔄 重新提炼要点</button>
              <button type="button" class="btn btn-sm" id="aud-to-meeting">🎙️ 送入会议纪要提取器</button>
            </div>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
              <select id="aud-save-target" class="select" style="width:120px">
                <option value="record">工作记录</option>
                <option value="knowledge">知识库</option>
              </select>
              <button type="button" class="btn btn-primary btn-sm" id="aud-save-vault">💾 归档入库</button>
            </div>
          </div>
        </div>
      </div>

      <div class="card" style="margin-top:16px">
        <h3 class="card-title" style="flex-wrap:wrap;gap:8px">
          <span>3. 转写与整理历史</span>
          <button type="button" class="btn btn-sm btn-danger" id="aud-clear-history">🗑️ 清空历史</button>
        </h3>
        <div class="aud-history-toolbar">
          <input id="aud-hist-q" type="search" class="input" style="flex:1 1 180px;min-width:0" placeholder="搜索转写标题、文件名或正文…" />
          <select id="aud-hist-mode" class="select select-sm" style="width:auto">
            <option value="">全部来源</option>
            <option value="whisper_api">Whisper STT</option>
            <option value="subtitle_parse">字幕时间轴</option>
            <option value="browser_speech">实时听写</option>
          </select>
        </div>
        <div class="aud-history-batch">
          <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
            <input type="checkbox" id="aud-hist-sel-all" /> 全选 (<span id="aud-hist-sel-cnt">0</span>)
          </label>
          <button type="button" class="btn btn-sm btn-danger" id="aud-hist-batch-del" disabled>🗑️ 批量删除</button>
        </div>
        <div id="aud-history-list" class="aud-history-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
      </div>
    `;

    const tabsEl = container.querySelector("#aud-tabs");
    const paneAudio = container.querySelector("#aud-pane-audio");
    const paneSub = container.querySelector("#aud-pane-subtitle");
    const fileInput = container.querySelector("#aud-file-input");
    const dropzone = container.querySelector("#aud-dropzone");
    const fileLabel = container.querySelector("#aud-file-label");
    const outTitle = container.querySelector("#aud-out-title");
    const outMd = container.querySelector("#aud-out-md");
    const outTags = container.querySelector("#aud-out-tags");
    const badgeEl = container.querySelector("#aud-result-badge");
    const segWrap = container.querySelector("#aud-segments-wrap");
    const playerWrap = container.querySelector("#aud-player-wrap");
    const playerEl = container.querySelector("#aud-player");
    const targetEl = container.querySelector("#aud-save-target");
    const histListEl = container.querySelector("#aud-history-list");
    const histQEl = container.querySelector("#aud-hist-q");
    const histModeEl = container.querySelector("#aud-hist-mode");
    const histSelAllEl = container.querySelector("#aud-hist-sel-all");
    const histSelCntEl = container.querySelector("#aud-hist-sel-cnt");
    const histBatchDelBtn = container.querySelector("#aud-hist-batch-del");

    container.querySelector("#aud-settings-btn").onclick = () => { window.location.hash = "#/settings"; };

    tabsEl.querySelectorAll(".aud-tab").forEach((btn) => {
      btn.onclick = () => {
        activeTab = btn.dataset.tab;
        tabsEl.querySelectorAll(".aud-tab").forEach((b) => b.classList.toggle("active", b === btn));
        paneAudio.classList.toggle("hidden", activeTab !== "audio");
        paneSub.classList.toggle("hidden", activeTab !== "subtitle");
      };
    });

    function showResult(item) {
      currentItem = item;
      revokeAudioUrl();
      outTitle.value = item.title || "";
      outMd.value = item.refined_markdown || item.transcript || "";
      const modeMap = {
        whisper_api: "Whisper STT",
        subtitle_parse: "字幕时间轴解析",
        browser_speech: "浏览器实时听写",
        audio_metadata_only: "本地音频托管",
      };
      badgeEl.textContent = modeMap[item.source_mode] || item.source_mode || "已完成";

      const segs = Array.isArray(item.segments) ? item.segments : [];
      if (segs.length) {
        segWrap.classList.remove("hidden");
        segWrap.innerHTML = segs
          .map(
            (s) => `
              <div class="aud-seg-row">
                <span class="aud-seg-ts">[${fmtSec(s.start)}]</span>
                ${s.speaker ? `<span class="aud-seg-spk">${esc(s.speaker)}:</span>` : ""}
                <span style="flex:1;min-width:0;word-break:break-word">${esc(s.text)}</span>
              </div>
            `
          )
          .join("");
      } else {
        segWrap.classList.add("hidden");
        segWrap.innerHTML = "";
      }

      if (item.media_filename) {
        playerWrap.classList.remove("hidden");
        fetchBlobUrlWithAuth(`/api/v1/plugins/audio-transcriber/media/${encodeURIComponent(item.job_id)}`)
          .then((objUrl) => {
            currentAudioObjUrl = objUrl;
            playerEl.src = objUrl;
          })
          .catch((err) => {
            playerWrap.classList.add("hidden");
            uiCtx.showToast(err?.message || "关联音频文件加载失败", "warning");
          });
      } else {
        playerWrap.classList.add("hidden");
        playerEl.removeAttribute("src");
      }
      renderHistoryList();
    }

    function resetOutput() {
      currentItem = null;
      revokeAudioUrl();
      outTitle.value = "";
      outMd.value = "";
      badgeEl.textContent = "等待处理";
      segWrap.classList.add("hidden");
      segWrap.innerHTML = "";
      playerWrap.classList.add("hidden");
      playerEl.removeAttribute("src");
    }

    function syncHistBatchUi() {
      const ids = historyItems.map((it) => it.job_id);
      const chkVis = ids.filter((id) => selectedHistIds.has(id)).length;
      histSelCntEl.textContent = String(selectedHistIds.size);
      histBatchDelBtn.disabled = selectedHistIds.size === 0;
      histSelAllEl.checked = ids.length > 0 && chkVis === ids.length;
      histSelAllEl.indeterminate = chkVis > 0 && chkVis < ids.length;
    }

    function renderHistoryList() {
      if (!historyItems.length) {
        histListEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">${histQEl.value.trim() || histModeEl.value ? "无匹配转写历史" : "暂无转写历史"}</div>`;
        syncHistBatchUi();
        return;
      }
      histListEl.innerHTML = historyItems
        .map(
          (it) => `
            <div class="aud-history-item ${currentItem && currentItem.job_id === it.job_id ? "active" : ""}" data-id="${esc(it.job_id)}">
              <div style="display:flex;align-items:flex-start;gap:8px;min-width:0;flex:1">
                <input type="checkbox" class="aud-hist-cb" data-id="${esc(it.job_id)}" ${selectedHistIds.has(it.job_id) ? "checked" : ""} aria-label="选择 ${esc(it.title)}" />
                <div style="min-width:0;flex:1">
                  <div style="font-weight:600;font-size:13px;word-break:break-word">${esc(it.title)}</div>
                  <div style="font-size:12px;color:var(--color-text-muted)">${esc(it.filename || "")} · ${esc(it.source_mode)} · ${esc(it.created_at || "")}</div>
                </div>
              </div>
              <div style="display:flex;gap:4px;flex-wrap:wrap;flex-shrink:0">
                <button type="button" class="btn btn-sm aud-edit-btn" data-id="${esc(it.job_id)}">✏️</button>
                <button type="button" class="btn btn-sm btn-danger aud-del-btn" data-id="${esc(it.job_id)}">删除</button>
              </div>
            </div>
          `
        )
        .join("");
      histListEl.querySelectorAll(".aud-hist-cb").forEach((cb) => {
        cb.onclick = (e) => e.stopPropagation();
        cb.onchange = () => {
          if (cb.checked) selectedHistIds.add(cb.dataset.id);
          else selectedHistIds.delete(cb.dataset.id);
          syncHistBatchUi();
        };
      });
      histListEl.querySelectorAll(".aud-history-item").forEach((el) => {
        el.onclick = (e) => {
          if (e.target.closest(".aud-del-btn, .aud-edit-btn, .aud-hist-cb")) return;
          const found = historyItems.find((x) => x.job_id === el.dataset.id);
          if (found) showResult(found);
        };
      });
      histListEl.querySelectorAll(".aud-edit-btn").forEach((btn) => {
        btn.onclick = (e) => {
          e.stopPropagation();
          const target = historyItems.find((x) => x.job_id === btn.dataset.id);
          if (!target) return;
          uiCtx.openModal({
            title: "✏️ 重命名转写记录",
            bodyHtml: `<div class="form-group"><label class="form-label">记录标题 *</label><input id="aud-ed-title" class="input" value="${esc(target.title || "")}" /></div>`,
            footerHtml: `<button type="button" class="btn" id="aud-ed-cancel">取消</button><button type="button" class="btn btn-primary" id="aud-ed-save">保存</button>`,
            onMount: (box, close) => {
              box.querySelector("#aud-ed-cancel").onclick = close;
              box.querySelector("#aud-ed-save").onclick = async () => {
                const nt = box.querySelector("#aud-ed-title").value.trim();
                if (!nt) return uiCtx.showToast("标题不能为空", "warning");
                try {
                  await uiCtx.api.patch(`history/${encodeURIComponent(target.job_id)}`, { title: nt });
                  if (currentItem && currentItem.job_id === target.job_id) {
                    currentItem.title = nt;
                    outTitle.value = nt;
                  }
                  close();
                  await loadHistory();
                  uiCtx.showToast("已更新标题", "success");
                } catch (err) {
                  uiCtx.showToast(err.message || "更新失败", "error");
                }
              };
            },
          });
        };
      });
      histListEl.querySelectorAll(".aud-del-btn").forEach((btn) => {
        btn.onclick = async (e) => {
          e.stopPropagation();
          const ok = await uiCtx.confirmDialog({
            title: "删除转写记录",
            message: "确认删除该条转写历史及关联音频？",
            confirmText: "确认删除",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`history/${encodeURIComponent(btn.dataset.id)}`);
            selectedHistIds.delete(btn.dataset.id);
            if (currentItem && currentItem.job_id === btn.dataset.id) resetOutput();
            await loadHistory();
            uiCtx.showToast("已删除历史记录", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });
      syncHistBatchUi();
    }

    async function loadHistory() {
      const qs = new URLSearchParams();
      if (histQEl.value.trim()) qs.set("q", histQEl.value.trim());
      if (histModeEl.value) qs.set("mode", histModeEl.value);
      const qStr = qs.toString();
      try {
        const res = await uiCtx.api.get(qStr ? `history?${qStr}` : "history");
        historyItems = res?.items || [];
        defaultTarget = res?.default_target || "record";
        targetEl.value = defaultTarget;
        renderHistoryList();
      } catch (err) {
        histListEl.innerHTML = `<div style="color:var(--color-danger);font-size:13px">加载失败：${esc(err.message)}</div>`;
      }
    }

    histQEl.oninput = () => loadHistory();
    histModeEl.onchange = () => loadHistory();
    histSelAllEl.onchange = () => {
      historyItems.forEach((it) => {
        if (histSelAllEl.checked) selectedHistIds.add(it.job_id);
        else selectedHistIds.delete(it.job_id);
      });
      renderHistoryList();
    };
    histBatchDelBtn.onclick = async () => {
      const ids = Array.from(selectedHistIds);
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除转写历史",
        message: `确认永久删除选中的 ${ids.length} 条转写记录及关联音频？`,
        confirmText: `确认删除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        await uiCtx.api.post("history/batch", { action: "delete", job_ids: ids });
        if (currentItem && ids.includes(currentItem.job_id)) resetOutput();
        ids.forEach((id) => selectedHistIds.delete(id));
        uiCtx.showToast("已批量删除选中记录", "success");
        await loadHistory();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    // Dropzone & file input
    dropzone.onclick = () => fileInput.click();
    dropzone.ondragover = (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    };
    dropzone.ondragleave = () => dropzone.classList.remove("dragover");
    dropzone.ondrop = (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
      const f = e.dataTransfer?.files?.[0];
      if (f) {
        selectedFile = f;
        fileLabel.textContent = `已选择音频：${f.name} (${(f.size / 1024).toFixed(1)} KB)`;
      }
    };
    fileInput.onchange = () => {
      const f = fileInput.files?.[0];
      if (f) {
        selectedFile = f;
        fileLabel.textContent = `已选择音频：${f.name} (${(f.size / 1024).toFixed(1)} KB)`;
      }
    };

    // Browser MediaRecorder + optional SpeechRecognition
    const recDot = container.querySelector("#aud-rec-dot");
    const recStatus = container.querySelector("#aud-rec-status");
    const recClock = container.querySelector("#aud-rec-clock");
    const recStartBtn = container.querySelector("#aud-rec-start");
    const recStopBtn = container.querySelector("#aud-rec-stop");
    const liveTextEl = container.querySelector("#aud-live-text");

    recStartBtn.onclick = async () => {
      if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
        uiCtx.showToast("当前浏览器不支持直接麦克风录音，请使用文件上传或字幕导入", "error");
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        recordedChunks = [];
        mediaRecorder = new MediaRecorder(stream);
        mediaRecorder.ondataavailable = (ev) => {
          if (ev.data && ev.data.size > 0) recordedChunks.push(ev.data);
        };
        mediaRecorder.onstop = () => {
          stream.getTracks().forEach((t) => t.stop());
          const blob = new Blob(recordedChunks, { type: mediaRecorder.mimeType || "audio/webm" });
          const ext = (blob.type || "").includes("ogg") ? "ogg" : "webm";
          selectedFile = new File([blob], `recording_${Date.now()}.${ext}`, { type: blob.type || "audio/webm" });
          fileLabel.textContent = `已完成录制：${selectedFile.name} (${(selectedFile.size / 1024).toFixed(1)} KB)`;
        };
        mediaRecorder.start(400);
        recSeconds = 0;
        recClock.textContent = "00:00";
        recTimer = setInterval(() => {
          recSeconds += 1;
          recClock.textContent = fmtSec(recSeconds);
        }, 1000);

        const SpeechCtor = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (SpeechCtor) {
          try {
            speechRec = new SpeechCtor();
            speechRec.continuous = true;
            speechRec.interimResults = false;
            speechRec.lang = container.querySelector("#aud-lang").value === "en" ? "en-US" : "zh-CN";
            speechRec.onresult = (event) => {
              let chunk = "";
              for (let i = event.resultIndex; i < event.results.length; i += 1) {
                if (event.results[i].isFinal) chunk += `${event.results[i][0].transcript}\n`;
              }
              if (chunk) liveTextEl.value += chunk;
            };
            speechRec.start();
          } catch (_) {
            speechRec = null;
          }
        }
        recDot.classList.add("recording");
        recStatus.textContent = "正在录音… 结束后点击停止即可载入转写";
        recStartBtn.classList.add("hidden");
        recStopBtn.classList.remove("hidden");
      } catch (err) {
        uiCtx.showToast(err.message || "无法获取麦克风权限", "error");
      }
    };

    recStopBtn.onclick = () => {
      if (recTimer) {
        clearInterval(recTimer);
        recTimer = null;
      }
      if (speechRec) {
        try { speechRec.stop(); } catch (_) {}
        speechRec = null;
      }
      if (mediaRecorder && mediaRecorder.state !== "inactive") {
        mediaRecorder.stop();
      }
      recDot.classList.remove("recording");
      recStatus.textContent = "录音已就绪，请点击「上传并转写整理」";
      recStartBtn.classList.remove("hidden");
      recStopBtn.classList.add("hidden");
    };

    container.querySelector("#aud-submit-audio").onclick = async () => {
      if (!selectedFile) {
        uiCtx.showToast("请先录制或选择一个音频文件", "error");
        return;
      }
      const btn = container.querySelector("#aud-submit-audio");
      btn.disabled = true;
      btn.textContent = "⏳ 处理中…";
      try {
        const fd = new FormData();
        fd.append("file", selectedFile);
        fd.append("title", container.querySelector("#aud-audio-title").value.trim());
        fd.append("language", container.querySelector("#aud-lang").value);
        fd.append("auto_refine", container.querySelector("#aud-audio-refine").checked ? "true" : "false");
        fd.append("browser_transcript", liveTextEl.value.trim());
        const res = await uiCtx.api.upload("transcribe", fd);
        await loadHistory();
        showResult(res);
        uiCtx.showToast("音频处理完成", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "音频处理失败", "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "🚀 上传并转写整理";
      }
    };

    container.querySelector("#aud-fill-sample").onclick = () => {
      container.querySelector("#aud-sub-title").value = "Q4 多模态生态插件评审录音";
      container.querySelector("#aud-sub-text").value =
        "1\n00:00:02,000 --> 00:00:07,000\n张伟: 决定先上线音频转写、表格透视和架构白板三个插件。\n\n" +
        "2\n00:00:08,000 --> 00:00:14,000\n李敏: 需要补充单元测试并确认离线无 API Key 也能优雅降级 TODO @李敏";
    };

    container.querySelector("#aud-submit-sub").onclick = async () => {
      const subFile = container.querySelector("#aud-sub-file").files?.[0] || null;
      const rawText = container.querySelector("#aud-sub-text").value.trim();
      if (!subFile && !rawText) {
        uiCtx.showToast("请选择字幕文件或粘贴逐字稿内容", "error");
        return;
      }
      const btn = container.querySelector("#aud-submit-sub");
      btn.disabled = true;
      btn.textContent = "⏳ 解析中…";
      try {
        const fd = new FormData();
        if (subFile) fd.append("file", subFile);
        fd.append("title", container.querySelector("#aud-sub-title").value.trim() || "字幕整理");
        fd.append("raw_text", rawText);
        fd.append("auto_refine", container.querySelector("#aud-sub-refine").checked ? "true" : "false");
        const res = await uiCtx.api.upload("parse-transcript", fd);
        await loadHistory();
        showResult(res);
        uiCtx.showToast("字幕解析整理完成", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "字幕解析失败", "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "✨ 解析并整理";
      }
    };

    container.querySelector("#aud-re-refine").onclick = async () => {
      if (!outMd.value.trim()) {
        uiCtx.showToast("当前没有可提炼的文本", "error");
        return;
      }
      try {
        const res = await uiCtx.api.post("ai-refine", {
          job_id: currentItem?.job_id || null,
          title: outTitle.value.trim() || "音频转写纪要",
          transcript: outMd.value,
        });
        outMd.value = res.refined_markdown || outMd.value;
        uiCtx.showToast(res.used_ai ? "已完成 AI 重新提炼" : "已完成本地规则重新提炼", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "提炼失败", "error");
      }
    };

    container.querySelector("#aud-to-meeting").onclick = () => {
      if (!outMd.value.trim()) {
        uiCtx.showToast("请先完成转写或输入纪要正文", "error");
        return;
      }
      localStorage.setItem(
        "worklog_audio_to_meeting_text",
        JSON.stringify({ title: outTitle.value.trim(), raw_text: outMd.value })
      );
      window.location.hash = "#/meeting-extractor";
    };

    container.querySelector("#aud-save-vault").onclick = async () => {
      const title = outTitle.value.trim();
      const content = outMd.value.trim();
      if (!title || !content) {
        uiCtx.showToast("归档标题和正文不能为空", "error");
        return;
      }
      const tags = outTags.value
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);
      try {
        const res = await uiCtx.api.post("save-to-vault", {
          job_id: currentItem?.job_id || null,
          target: targetEl.value,
          title,
          content,
          include_audio: true,
          tags,
        });
        uiCtx.showToast(`已成功归档至${res.entity_type === "knowledge" ? "知识库" : "工作记录"}`, "success");
        await uiCtx.refreshLookups?.();
      } catch (err) {
        uiCtx.showToast(err.message || "归档失败", "error");
      }
    };

    container.querySelector("#aud-clear-history").onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空转写历史",
        message: "确认清空所有转写历史记录及关联音频吗？",
        confirmText: "确认清空",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("history");
        selectedHistIds.clear();
        resetOutput();
        await loadHistory();
        uiCtx.showToast("已清空转写历史", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "清空失败", "error");
      }
    };

    await loadHistory();
  }

  async function renderWidget(bodyEl) {
    bodyEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">加载中…</div>`;
    try {
      const res = await uiCtx.api.get("history");
      const items = (res?.items || []).slice(0, 3);
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
          <span class="badge">累计转写 ${Number(res?.total || 0)} 次</span>
          <a href="#/audio-transcriber" class="btn btn-sm btn-primary">打开录音转写</a>
        </div>
        ${
          items.length
            ? items
                .map(
                  (it) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px dashed var(--color-border)">🎙️ ${esc(it.title)} <span style="color:var(--color-text-muted)">(${esc(it.source_mode)})</span></div>`
                )
                .join("")
            : `<div style="font-size:12px;color:var(--color-text-muted)">支持录音/Whisper/SRT字幕整理</div>`
        }
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("audio-transcriber", {
    label: "录音转写",
    icon: "🎙️",
    render: renderPage,
  });

  uiCtx.registerDashboardWidget({
    id: "audio-transcriber-widget",
    title: "🎙️ 音频与会议录音转写",
    defaultHidden: true,
    render: renderWidget,
  });
}
