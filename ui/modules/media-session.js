(() => {
  /**
   * SnapPlayer 미디어 열기 · 공식 트랙 선택 · 세션 교체 경계 관리 모듈.
   *
   * YouTube 메타데이터 조회와 사용자 선택 모달 확정을 기존 세션 중단/피드 초기화보다
   * 앞서 수행해 모달 취소 시 기존 재생·교정 상태를 보존하고, 공식 더빙 오디오 오류 리스너를
   * 토큰 기반으로 수명 관리합니다.
   */
  function _msTr(key, fallback, vars = null) {
    const fn = typeof window !== "undefined" ? window.SnapI18n?.t : null;
    if (typeof fn === "function") {
      const out = fn(key, vars);
      if (out && out !== key) return out;
    }
    if (vars && typeof vars === "object" && typeof fallback === "string") {
      let txt = fallback;
      for (const [k, v] of Object.entries(vars)) txt = txt.replaceAll(`{${k}}`, String(v ?? ""));
      return txt;
    }
    return fallback;
  }

  const YOUTUBE_LANG_LABELS = {
    ko: "한국어",
    en: "영어",
    ja: "일본어",
    zh: "중국어",
    es: "스페인어",
    fr: "프랑스어",
    de: "독일어",
    pt: "포르투갈어",
    ru: "러시아어",
    vi: "베트남어",
    th: "태국어",
    id: "인도네시아어",
    hi: "힌디어",
    ar: "아랍어",
  };

  function parseYouTubeStartSec(rawUrl) {
    const raw = String(rawUrl || "").trim();
    if (!raw) return 0;
    try {
      const normalized = /^https?:\/\//i.test(raw) ? raw : `https://${raw}`;
      const u = new URL(normalized);
      const hashParams = new URLSearchParams(String(u.hash || "").replace(/^#/, ""));
      const token = (
        u.searchParams.get("t") ||
        u.searchParams.get("start") ||
        u.searchParams.get("time_continue") ||
        hashParams.get("t") ||
        hashParams.get("start") ||
        ""
      ).trim();
      if (!token) return 0;
      if (/^\d+(?:\.\d+)?$/.test(token)) {
        return Math.max(0, Math.floor(Number(token)));
      }
      const hms = token.match(/^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?$/i);
      if (hms && (hms[1] || hms[2] || hms[3])) {
        const total =
          Number(hms[1] || 0) * 3600 +
          Number(hms[2] || 0) * 60 +
          Number(hms[3] || 0);
        return Math.max(0, Math.floor(total));
      }
    } catch {
      const m = raw.match(/[?&#](?:t|start|time_continue)=(\d+)/i);
      if (m) return Math.max(0, Number(m[1]) || 0);
    }
    return 0;
  }

  function createController(deps) {
    const {
      state,
      el,
      resolvePlayerTargetLangForSource,
      showAppDialog,
      attachLiveVideo,
      attachPairedAudioMeta,
      stopLiveSession,
      startLiveSession,
      rebuildLiveTranscript,
      resolveYouTubeMetadata,
      showYouTubeBootOverlay,
      hideYouTubeBootOverlay,
      updateYouTubeBootStage,
      setLiveStatusBadge,
      setLiveWorkProgress,
      syncPlayerWorkAction,
      syncPlayerPathDisplay,
      recordRecentTitle,
      extractYouTubeVideoIdClient,
      applyYouTubeBootThumbnail,
      isYouTubeUrl,
      isMultiSourceOrPlaylistInput,
      expandPlayerPlaylist,
      extractYouTubePlaylistParam,
      ensureTtsDubber,
      syncTtsTickTimer,
      updateLiveSubtitleSourceBar,
      showToast,
      getLivePlaybackFeedback,
      getYoutubeClipboardPreview,
      showAutoPolicyChip,
      syncHudControls,
      onYoutubeAudioModePersisted,
    } = deps;

    function resolveYoutubeTargetLangBase(mediaMeta) {
      const targetLang = resolvePlayerTargetLangForSource(
        mediaMeta?.original_language || el("playerSourceLang")?.value || "auto"
      );
      return String(targetLang || "ko").split("-")[0].trim().toLowerCase() || "ko";
    }

    function findYoutubeDubTrackByLang(mediaMeta, langCode = "") {
      const tracks = Array.isArray(mediaMeta?.dubbed_audio_tracks) ? mediaMeta.dubbed_audio_tracks : [];
      if (!tracks.length) return null;
      const norm = String(langCode || "").split("-")[0].trim().toLowerCase();
      if (!norm) return null;
      return (
        tracks.find(
          (track) =>
            String(track?.lang_base || track?.lang || "").split("-")[0].trim().toLowerCase() === norm
        ) || null
      );
    }

    function findMatchingYoutubeDubTrack(mediaMeta) {
      const normTarget = resolveYoutubeTargetLangBase(mediaMeta);
      if (!normTarget) return null;
      return findYoutubeDubTrackByLang(mediaMeta, normTarget);
    }

    function findMatchingYoutubeOfficialSub(mediaMeta) {
      const official = Array.isArray(mediaMeta?.subtitle_info?.official_langs)
        ? mediaMeta.subtitle_info.official_langs
        : [];
      if (!official.length) return null;
      const normTarget = resolveYoutubeTargetLangBase(mediaMeta);
      if (!normTarget) return null;
      const matched = official.find(
        (lang) => String(lang || "").split("-")[0].trim().toLowerCase() === normTarget
      );
      if (!matched) return null;
      return {
        lang: String(matched).trim(),
        lang_base: normTarget,
        label: _msTr(`lang.${normTarget}`, YOUTUBE_LANG_LABELS[normTarget] || String(matched).trim()),
        is_auto: false,
      };
    }

    function findMatchingYoutubeAutoTargetSub(mediaMeta) {
      const subInfo = mediaMeta?.subtitle_info;
      if (!subInfo || typeof subInfo !== "object") return null;
      const normTarget = resolveYoutubeTargetLangBase(mediaMeta);
      if (!normTarget) return null;
      const pool = [
        ...(Array.isArray(subInfo.auto_langs) ? subInfo.auto_langs : []),
        ...(Array.isArray(subInfo.auto_target_langs) ? subInfo.auto_target_langs : []),
      ];
      const matched = pool.find(
        (lang) => String(lang || "").split("-")[0].trim().toLowerCase() === normTarget
      );
      if (!matched) return null;
      return {
        lang: String(matched).trim(),
        lang_base: normTarget,
        label: _msTr(`lang.${normTarget}`, YOUTUBE_LANG_LABELS[normTarget] || String(matched).trim()),
        is_auto: true,
      };
    }

    function getYoutubeTrackPolicy() {
      const val = String(el("playerYoutubeTrackPolicy")?.value || "auto").trim().toLowerCase();
      return val === "ai" || val === "prompt" ? val : "auto";
    }

    function inspectYoutubeCreatorChoices(mediaMeta, opts = {}) {
      if (
        opts?.resumeStateKey ||
        opts?.skipNativeDubPrompt ||
        opts?.sourceOverride ||
        opts?.rerunMode ||
        opts?.forceHardsubOcr
      ) {
        return null;
      }
      const overlayOn = Boolean(el("liveOverlayEnabled")?.checked ?? true);
      const ttsOn = Boolean(el("liveTtsEnabled")?.checked || state.ytNativeDubPreferred);
      if (!overlayOn) return null;
      const matchedDub = ttsOn ? findMatchingYoutubeDubTrack(mediaMeta) : null;
      const matchedOfficialSub = findMatchingYoutubeOfficialSub(mediaMeta);
      if (!matchedDub && !matchedOfficialSub) return null;
      const matchedAutoTargetSub =
        matchedDub && !matchedOfficialSub ? findMatchingYoutubeAutoTargetSub(mediaMeta) : null;
      const hasSourceCaptions = Boolean(
        mediaMeta?.subtitle_info?.has_official || mediaMeta?.subtitle_info?.has_auto
      );
      const normTarget = resolveYoutubeTargetLangBase(mediaMeta);
      return {
        matchedDub,
        matchedOfficialSub,
        matchedAutoTargetSub,
        hasSourceCaptions,
        ttsOn,
        langBase: normTarget,
        langLabel:
          matchedDub?.label ||
          matchedOfficialSub?.label ||
          matchedAutoTargetSub?.label ||
          _msTr(`lang.${normTarget}`, YOUTUBE_LANG_LABELS[normTarget] || normTarget),
      };
    }

    /**
     * 모달 없이 유튜브 이전 작업·공식 더빙·자막 우선순위를 결정합니다.
     * - hasSaved가 있으면 교정본 유무와 무관하게 즉시 이어보기("resume")
     * - 첫 재생 시에는 공식 더빙 유지 + 자동생성 자막 대신 앱 AI 자막("creator_dub_ai_sub") 우선
     */
    function resolveYoutubeAutoTrackPlan(creatorChoices, mediaMeta = null, opts = {}) {
      const policy = opts?.trackPolicy || getYoutubeTrackPolicy();
      const saved = mediaMeta?.saved_state;
      const hasSaved = Boolean(saved?.has_saved && Number(saved?.segment_count || 0) > 0);
      const savedCount = hasSaved ? Number(saved?.segment_count || 0) : 0;
      const savedAudioMode = String(saved?.audio_mode || "").trim();
      const savedDubLang = savedAudioMode.startsWith("yt_dub:")
        ? savedAudioMode.slice(7).split("-")[0].trim().toLowerCase()
        : savedAudioMode === "yt_dub"
        ? resolveYoutubeTargetLangBase(mediaMeta)
        : "";
      const savedDubTrack = savedDubLang ? findYoutubeDubTrackByLang(mediaMeta, savedDubLang) : null;

      if (hasSaved) {
        return {
          action: "resume",
          policy,
          hasSaved: true,
          savedCount,
          savedHasEdits: Boolean(saved?.has_user_edits),
          savedDubTrack: policy === "ai" ? null : savedDubTrack,
          chipKind: "resume",
          langLabel:
            savedDubTrack?.label ||
            creatorChoices?.langLabel ||
            _msTr("lang." + resolveYoutubeTargetLangBase(mediaMeta), YOUTUBE_LANG_LABELS[resolveYoutubeTargetLangBase(mediaMeta)] || "한국어"),
        };
      }

      if (!creatorChoices) return null;

      if (policy === "ai") {
        return {
          action: "ai",
          policy,
          hasSaved: false,
          savedCount: 0,
          savedHasEdits: false,
          savedDubTrack: null,
          chipKind: "ai",
          langLabel: creatorChoices.langLabel,
        };
      }

      const preferSubtitles = Boolean(el("playerPreferSubtitles")?.checked);
      if (creatorChoices.matchedDub && creatorChoices.matchedOfficialSub) {
        return {
          action: "creator",
          policy,
          hasSaved: false,
          savedCount: 0,
          savedHasEdits: false,
          savedDubTrack: creatorChoices.matchedDub,
          chipKind: "creator_dub_sub",
          langLabel: creatorChoices.langLabel,
        };
      }
      if (creatorChoices.matchedDub) {
        return {
          action: "creator_dub_ai_sub",
          policy,
          hasSaved: false,
          savedCount: 0,
          savedHasEdits: false,
          savedDubTrack: creatorChoices.matchedDub,
          chipKind: "creator_dub_ai_sub",
          langLabel: creatorChoices.langLabel,
        };
      }
      if (creatorChoices.matchedOfficialSub) {
        if (creatorChoices.ttsOn || preferSubtitles) {
          return {
            action: "creator",
            policy,
            hasSaved: false,
            savedCount: 0,
            savedHasEdits: false,
            savedDubTrack: null,
            chipKind: "creator_sub",
            langLabel: creatorChoices.langLabel,
          };
        }
        return {
          action: "ai",
          policy,
          hasSaved: false,
          savedCount: 0,
          savedHasEdits: false,
          savedDubTrack: null,
          chipKind: "ai",
          langLabel: creatorChoices.langLabel,
        };
      }
      return null;
    }

    async function promptYoutubeCreatorMediaChoice(
      {
        matchedDub,
        matchedOfficialSub,
        matchedAutoTargetSub,
        ttsOn,
        langLabel,
      },
      mediaMeta = null
    ) {
      const saved = mediaMeta?.saved_state;
      const hasSaved = Boolean(saved?.has_saved && Number(saved?.segment_count || 0) > 0);
      const savedDesc = hasSaved
        ? `${_msTr("ytChoice.savedDesc", "{count}문장", { count: saved.segment_count })}${saved?.has_user_edits ? _msTr("ytChoice.savedWithEdits", " · 교정본 포함") : ""}`
        : "";
      const hasAnyYoutubeTargetSub = Boolean(matchedOfficialSub || matchedAutoTargetSub);
      const creatorLabel =
        matchedDub && matchedOfficialSub
          ? _msTr("ytChoice.creatorDubOfficial", "유튜브 더빙·일반 자막 (미처리)")
          : matchedDub && matchedAutoTargetSub
          ? _msTr("ytChoice.creatorDubAuto", "유튜브 더빙·생성 자막 (미처리)")
          : matchedDub
          ? _msTr("ytChoice.creatorDubAiSub", "유튜브 더빙 + 자막 AI 생성")
          : ttsOn
          ? _msTr("ytChoice.creatorSubDub", "유튜버 자막 사용 · 더빙")
          : _msTr("ytChoice.creatorSubOnly", "유튜버 자막 사용 (미처리)");
      const aiLabel =
        !matchedDub && matchedOfficialSub && ttsOn
          ? _msTr("ytChoice.aiScratch", "앱에서 처음부터 생성")
          : !matchedDub && matchedOfficialSub
          ? _msTr("ytChoice.aiSubOnly", "앱에서 직접 자막 생성")
          : _msTr("ytChoice.aiBoth", "앱에서 직접 자막·더빙 생성");

      let title = _msTr("ytChoice.titleSub", "유튜버 공식 자막 감지 ({lang})", { lang: langLabel });
      let baseMsg = ttsOn
        ? _msTr(
            "ytChoice.msgSubDub",
            "유튜브 공식 더빙은 없지만, 자동 생성이 아닌 유튜버가 직접 제작한 {lang} 공식 자막이 있습니다.\n\n유튜버 공식 자막(번역 미처리)을 그대로 표시하고 이 자막으로 AI 더빙을 생성할지, 앱에서 처음부터 새로 생성할지 선택해 주세요.",
            { lang: langLabel }
          )
        : _msTr(
            "ytChoice.msgSubOnly",
            "이 영상에는 자동 생성 자막이 아닌 유튜버가 직접 제작한 {lang} 공식 자막이 있습니다.\n\n번역·음성인식 없이 유튜버 공식 자막을 그대로 표시할지, 앱에서 직접 AI 자막을 새로 생성할지 선택해 주세요.",
            { lang: langLabel }
          );
      if (matchedDub && matchedOfficialSub) {
        title = _msTr("ytChoice.titleDubSub", "유튜브 공식 더빙·자막 감지 ({lang})", { lang: langLabel });
        baseMsg = _msTr(
          "ytChoice.msgDubOfficial",
          "이 영상에는 유튜브 {lang} 공식 더빙 오디오와 {lang} 일반(공식) 자막이 모두 있습니다.\n\n공식 더빙·일반 자막을 미처리 상태로 바로 볼지, 더빙은 유지하고 자막만 앱 AI로 생성할지, 자막·더빙을 모두 새로 생성할지 선택해 주세요.",
          { lang: langLabel }
        );
      } else if (matchedDub && matchedAutoTargetSub) {
        title = _msTr("ytChoice.titleDubAutoSub", "유튜브 공식 더빙·생성 자막 감지 ({lang})", { lang: langLabel });
        baseMsg = _msTr(
          "ytChoice.msgDubAuto",
          "이 영상에는 유튜브 {lang} 공식 더빙 오디오가 있습니다. ({lang} 일반 자막은 없으나 유튜브 자동 생성 자막이 있어 우선 폴백 가능)\n\n공식 더빙과 유튜브 생성 자막(미처리)을 함께 볼지, 더빙은 유지하고 자막만 앱 AI로 생성할지, 자막·더빙 모두 새로 생성할지 선택해 주세요.",
          { lang: langLabel }
        );
      } else if (matchedDub) {
        title = _msTr("ytChoice.titleDub", "유튜브 공식 더빙 감지 ({lang})", { lang: langLabel });
        baseMsg = _msTr(
          "ytChoice.msgDubOnly",
          "이 영상에는 유튜브 {lang} 공식 더빙 오디오가 있으나, {lang} 일반·자동 자막이 제공되지 않습니다.\n\n유튜브 공식 더빙에 자막만 앱 AI로 붙여 재생할지, 자막·더빙을 모두 앱에서 직접 생성할지 선택해 주세요.",
          { lang: langLabel }
        );
      }

      if (hasSaved) {
        const altVal = matchedDub && !hasAnyYoutubeTargetSub ? "creator_dub_ai_sub" : "creator";
        return showAppDialog({
          title,
          message: _msTr(
            "ytChoice.msgResume",
            "이전에 저장된 자막({desc})이 있습니다. 저장된 교정본과 진행 위치를 이어보거나, 유튜브 공식 트랙·직접 생성으로 전환할 수 있습니다.\n(닫기/ESC 시 아무 작업 없이 취소됩니다)",
            { desc: savedDesc }
          ),
          mode: "confirm",
          confirmText: _msTr("ytChoice.btnResume", "이전 작업 이어보기 ({desc})", { desc: savedDesc }),
          altText: creatorLabel,
          cancelText: aiLabel,
          confirmValue: "resume",
          altValue: altVal,
          cancelValue: "ai",
          dismissValue: null,
          tone: "primary",
          optionLabel:
            matchedDub && hasAnyYoutubeTargetSub
              ? _msTr("ytChoice.optSubAi", "유튜브 더빙 선택 시 자막만 앱 AI로 따로 생성")
              : "",
          transformResult: (val, checked) =>
            val === "creator" && checked ? "creator_dub_ai_sub" : val,
        });
      }

      if (matchedDub && hasAnyYoutubeTargetSub) {
        return showAppDialog({
          title,
          message: baseMsg,
          mode: "confirm",
          confirmText: creatorLabel,
          altText: _msTr("ytChoice.optSubAi", "자막만 앱 AI 생성 (더빙 유지)"),
          cancelText: aiLabel,
          confirmValue: "creator",
          altValue: "creator_dub_ai_sub",
          cancelValue: "ai",
          dismissValue: null,
          tone: "primary",
        });
      }

      return showAppDialog({
        title,
        message: baseMsg,
        mode: "confirm",
        confirmText: creatorLabel,
        cancelText: aiLabel,
        confirmValue: matchedDub ? "creator_dub_ai_sub" : "creator",
        cancelValue: "ai",
        dismissValue: null,
        tone: "primary",
      });
    }

    function captureOriginalAudioMeta(mediaMeta) {
      if (!mediaMeta || mediaMeta.yt_native_dub_active) return;
      state.liveOriginalYoutubeAudioMeta = {
        paired_audio: Boolean(mediaMeta.paired_audio),
        force_paired_audio: Boolean(mediaMeta.force_paired_audio),
        audio_preview_url: mediaMeta.audio_preview_url || null,
        hls_url: mediaMeta.hls_url || null,
      };
    }

    function clearNativeDubErrorListener() {
      if (typeof state._nativeDubErrorCleanup === "function") {
        try {
          state._nativeDubErrorCleanup();
        } catch {}
        state._nativeDubErrorCleanup = null;
      }
    }

    function deactivateYoutubeNativeDubPlayback({ audioSwapOnly = true, targetAiDub = false } = {}) {
      clearNativeDubErrorListener();
      const wasActive = Boolean(state.ytNativeDubActive);
      state.ytNativeDubActive = false;
      state.ytNativeDubLang = "";
      state.ytNativeDubLabel = "";
      const video = el("liveVideo");
      const pairedAudio = el("livePairedAudio");
      const orig = state.liveOriginalYoutubeAudioMeta || state.liveMediaMeta || null;
      if (state.liveMediaMeta && state.liveMediaMeta.yt_native_dub_active) {
        const cleanedMeta = {
          ...state.liveMediaMeta,
          yt_native_dub_active: false,
          ...(orig
            ? {
                paired_audio: Boolean(orig.paired_audio),
                force_paired_audio: Boolean(orig.force_paired_audio),
                audio_preview_url: orig.audio_preview_url || null,
              }
            : {}),
        };
        if (!cleanedMeta.force_paired_audio) delete cleanedMeta.force_paired_audio;
        state.liveMediaMeta = cleanedMeta;
      }
      if (audioSwapOnly && pairedAudio && video) {
        const curTime = Number(video.currentTime || 0);
        const isPlaying = !video.paused && !video.ended;
        const restoreMeta =
          orig && orig.hls_url && !orig.force_paired_audio
            ? null
            : orig?.paired_audio && orig?.audio_preview_url
            ? orig
            : null;
        attachPairedAudioMeta(video, pairedAudio, restoreMeta);
        if (restoreMeta && pairedAudio.getAttribute?.("src")) {
          try {
            if (Number.isFinite(curTime) && curTime > 0) pairedAudio.currentTime = curTime;
            if (isPlaying) pairedAudio.play?.().catch?.(() => {});
          } catch {}
        }
      }
      if (wasActive && !targetAiDub) {
        const restoredDubber = ensureTtsDubber();
        if (restoredDubber && el("liveTtsEnabled")) {
          restoredDubber.setEnabled(Boolean(el("liveTtsEnabled").checked));
          syncTtsTickTimer();
        }
      }
      syncHudControls?.();
      syncPlayerWorkAction();
      onYoutubeAudioModePersisted?.("");
      return true;
    }

    function activateYoutubeNativeDubPlayback(
      videoPath,
      mediaMeta,
      track,
      { skipPlay = false, loadToken = null, audioSwapOnly = false, preserveSubtitleBar = false } = {}
    ) {
      captureOriginalAudioMeta(mediaMeta || state.liveMediaMeta);
      const playbackToken = (state.livePlaybackToken = (state.livePlaybackToken || 0) + 1);
      const langBase = String(track?.lang_base || track?.lang || "ko").split("-")[0].trim().toLowerCase() || "ko";
      const langLabel = String(
        track?.label || _msTr(`lang.${langBase}`, YOUTUBE_LANG_LABELS[langBase] || langBase)
      ).trim();
      const baseMeta = mediaMeta || state.liveMediaMeta || {};
      const nativeMeta = {
        ...baseMeta,
        paired_audio: true,
        force_paired_audio: true,
        yt_native_dub_active: true,
        audio_preview_url: `/api/media/youtube-audio?url=${encodeURIComponent(videoPath)}&audio_lang=${encodeURIComponent(langBase)}`,
      };
      clearNativeDubErrorListener();
      state.ytNativeDubActive = true;
      state.ytNativeDubLang = langBase;
      state.ytNativeDubLabel = langLabel;
      const dubber = ensureTtsDubber();
      if (dubber) {
        dubber.setEnabled(false);
        syncTtsTickTimer();
      }
      const pairedAudio = el("livePairedAudio");
      const video = el("liveVideo");
      if (audioSwapOnly && video && pairedAudio) {
        state.liveMediaMeta = nativeMeta;
        const curTime = Number(video.currentTime || 0);
        const isPlaying = !video.paused && !video.ended;
        attachPairedAudioMeta(video, pairedAudio, nativeMeta);
        try {
          if (Number.isFinite(curTime) && curTime > 0) pairedAudio.currentTime = curTime;
          if (!skipPlay && isPlaying) pairedAudio.play?.().catch?.(() => {});
        } catch {}
      } else {
        attachLiveVideo(videoPath, nativeMeta);
      }
      if (pairedAudio) {
        const onNativeDubError = () => {
          if (playbackToken !== state.livePlaybackToken || state.liveVideoPath !== videoPath) return;
          if (!state.ytNativeDubActive) return;
          state.ytNativeDubActive = false;
          state.ytNativeDubLang = "";
          state.ytNativeDubLabel = "";
          const origMeta = state.liveOriginalYoutubeAudioMeta || mediaMeta;
          attachPairedAudioMeta(video, pairedAudio, origMeta?.paired_audio ? origMeta : null);
          const restoredDubber = ensureTtsDubber();
          if (restoredDubber && el("liveTtsEnabled")) {
            restoredDubber.setEnabled(Boolean(el("liveTtsEnabled").checked));
            syncTtsTickTimer();
          }
          syncHudControls?.();
          onYoutubeAudioModePersisted?.("");
          if (el("liveStatusMessage")) {
            el("liveStatusMessage").textContent = _msTr(
              "ytChoice.nativeDubErrStatus",
              "유튜브 더빙 트랙을 열지 못해 원어 오디오로 복귀했습니다."
            );
          }
          showToast(
            _msTr("ytChoice.nativeDubErrTitle", "유튜브 더빙 트랙 재생 실패"),
            _msTr("ytChoice.nativeDubErrBody", "원어 오디오로 자동 복귀했습니다."),
            true
          );
        };
        pairedAudio.addEventListener("error", onNativeDubError, { once: true });
        state._nativeDubErrorCleanup = () => {
          pairedAudio.removeEventListener("error", onNativeDubError);
        };
      }
      hideYouTubeBootOverlay();
      if (!audioSwapOnly) {
        setLiveWorkProgress({ active: false, phase: "idle", percent: 0, chunkPercent: 0, message: "" });
        setLiveStatusBadge("ready");
      }
      if (!audioSwapOnly && el("liveStatusMessage")) {
        el("liveStatusMessage").textContent = _msTr(
          "ytChoice.nativeDubStatus",
          "유튜브 공식 더빙({lang}) 재생 중 · AI 미처리 (재작업으로 자막·AI더빙 생성 가능)",
          { lang: langLabel }
        );
      }
      if (!preserveSubtitleBar) {
        updateLiveSubtitleSourceBar({
          kind: "youtube_native_dub",
          label: _msTr("ytChoice.nativeDubSource", "유튜브 공식 더빙 · {lang} (미처리)", { lang: langLabel }),
          restoredFromSave: false,
        });
      }
      syncHudControls?.();
      syncPlayerWorkAction();
      onYoutubeAudioModePersisted?.(`yt_dub:${langBase}`);
      if (!skipPlay) {
        el("liveVideo")?.play().catch(() => {});
      }
      return nativeMeta;
    }

    async function loadAndStartLiveVideo(videoPath, opts = {}) {
      const cleanPath = (videoPath || "").trim();
      if (!cleanPath) return;
      const forceReplace = Boolean(opts.forceReplace);
      if (!forceReplace && (state.liveStarting || state.liveResolving)) return;
      const launchedFromHome = Boolean(
        opts.fromYoutubeHome ||
          (typeof window !== "undefined" && window.__snapYoutubeHome?.isActive?.())
      );
      const wasPlayingBefore = Boolean(
        !launchedFromHome && el("liveVideo") && !el("liveVideo").paused && !el("liveVideo").ended
      );
      if (!opts.prepareYoutubeHandoff && typeof window !== "undefined") {
        window.__snapYoutubeHome?.leave?.({ resumePlayback: false });
      }
      getLivePlaybackFeedback?.()?.clearLoadFailure();
      getYoutubeClipboardPreview?.()?.dismiss();

      state.liveHandoffPreload?.release();
      const loadToken = (state.liveLoadToken || 0) + 1;
      state.liveLoadToken = loadToken;
      if (opts.youtubePlayback) state._openedFromYoutubeHome = true;
      if (forceReplace) {
        state.liveStarting = false;
        state.liveResolving = false;
      }

      if (!opts.keepPlaylist && isMultiSourceOrPlaylistInput(cleanPath)) {
        const rawLines = cleanPath.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        const expandedOk = await expandPlayerPlaylist(rawLines, { autoplay: true });
        if (expandedOk) return;
      }
      if (loadToken !== state.liveLoadToken) return;

      if (!opts.keepPlaylist) {
        const plistId = extractYouTubePlaylistParam(cleanPath);
        if (plistId) {
          const vidId = extractYouTubeVideoIdClient(cleanPath);
          expandPlayerPlaylist([`https://www.youtube.com/playlist?list=${encodeURIComponent(plistId)}`], {
            preferredVideoId: vidId,
            autoplay: false,
          });
        }
      }

      const isYtTarget = isYouTubeUrl(cleanPath);
      const requestedStartSec = opts.youtubePlayback?.seconds ?? (
        isYtTarget ? parseYouTubeStartSec(cleanPath) : Math.max(0, Number(opts.initialStartSec || 0))
      );
      const prevPathInputValue = el("playerVideoPath").value;
      const prevStatusText = el("liveStatusMessage")?.textContent || "";
      const prevBadge = state.liveSessionId ? (state.liveCompleted ? "completed" : "ready") : "idle";
      state.liveResolving = true;
      syncPlayerWorkAction();
      let resolvedPath = cleanPath;
      let mediaMeta = null;
      let startSessionOpts = null;
      let shouldAutoPlayAfterNative = false;
      let autoPlan = null;
      try {
        if (isYtTarget) {
          showYouTubeBootOverlay(cleanPath);
          setLiveStatusBadge("loading");
          if (el("liveStatusMessage")) {
            el("liveStatusMessage").textContent = _msTr("ytChoice.ytAnalyzing", "유튜브 영상 정보 및 실시간 스트림 분석 중...");
          }
          setLiveWorkProgress({
            active: true,
            phase: "probe",
            percent: 2,
            chunkPercent: 5,
            message: _msTr("ytChoice.ytProbing", "유튜브 링크 확인 · 스트림 연결 중..."),
            resetClock: !state.liveSessionId,
          });
          try {
            mediaMeta = opts.mediaMeta || await resolveYouTubeMetadata(cleanPath);
            if (opts.prepareYoutubeHandoff && mediaMeta.preview_url?.startsWith("/api/media/youtube-stream?")) {
              const audioUrl = mediaMeta.audio_preview_url;
              // Let Chromium start decoding from the first bytes of the upstream Range.
              mediaMeta = {
                ...mediaMeta, hls_url: "", preview_url: `${mediaMeta.preview_url}&handoff=1`,
                audio_preview_url: audioUrl?.startsWith("/api/media/youtube-audio?") ? `${audioUrl}&handoff=1` : audioUrl,
              };
            }
            if (loadToken !== state.liveLoadToken) {
              return;
            }
            // Keep the Shorts route so the reverse handoff can reopen the feed.
            resolvedPath = /^https?:\/\/(?:www\.|m\.)?youtube\.com\/shorts\//i.test(cleanPath)
              ? cleanPath : mediaMeta.webpage_url || cleanPath;
            const curBg = el("liveYoutubeBootBg");
            if (curBg && (curBg.classList.contains("hidden") || !curBg.getAttribute("src") || curBg.naturalWidth === 0)) {
              applyYouTubeBootThumbnail(
                mediaMeta?.thumbnail || "",
                extractYouTubeVideoIdClient(resolvedPath) || extractYouTubeVideoIdClient(cleanPath)
              );
            }
            updateYouTubeBootStage(
              "stream",
              mediaMeta?.title
                ? _msTr("ytChoice.ytStreamNamed", "{title} · 선택 확인 중...", { title: mediaMeta.title })
                : _msTr("ytChoice.ytStreamReady", "유튜브 스트림 연결 완료 · 확인 중...")
            );
          } catch (err) {
            if (loadToken !== state.liveLoadToken) return;
            hideYouTubeBootOverlay();
            setLiveWorkProgress({ active: false, phase: "idle", percent: 0, chunkPercent: 0, message: "" });
            if (!state.liveSessionId) {
              el("playerVideoPath").value = prevPathInputValue;
              syncPlayerPathDisplay();
              setLiveStatusBadge("failed");
              if (el("liveStatusMessage")) {
                el("liveStatusMessage").textContent = err.message;
              }
              getLivePlaybackFeedback?.()?.showLoadFailure(
                _msTr("ytChoice.ytOpenErrPrefix", "유튜브 영상을 열지 못했습니다. {msg}", { msg: err.message }),
                () => loadAndStartLiveVideo(cleanPath, opts)
              );
            } else {
              setLiveStatusBadge(prevBadge);
              if (el("liveStatusMessage")) {
                el("liveStatusMessage").textContent = prevStatusText;
              }
              showToast(_msTr("ytChoice.ytOpenErrTitle", "유튜브 영상을 열지 못했습니다"), err.message, true);
            }
            return;
          }
        }
        if (loadToken !== state.liveLoadToken) {
          return;
        }
        if (isYtTarget && mediaMeta) {
          captureOriginalAudioMeta(mediaMeta);
        }
        const creatorChoices = isYtTarget && mediaMeta ? inspectYoutubeCreatorChoices(mediaMeta, opts) : null;
        const trackPolicy = getYoutubeTrackPolicy();
        autoPlan =
          isYtTarget &&
          mediaMeta &&
          trackPolicy !== "prompt" &&
          !opts?.resumeStateKey &&
          !opts?.skipNativeDubPrompt &&
          !opts?.sourceOverride &&
          !opts?.rerunMode &&
          !opts?.forceHardsubOcr
            ? resolveYoutubeAutoTrackPlan(creatorChoices, mediaMeta, { trackPolicy })
            : null;
        let choiceAction = autoPlan ? autoPlan.action : null;
        if (creatorChoices && trackPolicy === "prompt") {
          choiceAction = await promptYoutubeCreatorMediaChoice(creatorChoices, mediaMeta);
          if (loadToken !== state.liveLoadToken) {
            return;
          }
          if (choiceAction === null) {
            hideYouTubeBootOverlay();
            setLiveWorkProgress({ active: false, phase: "idle", percent: 0, chunkPercent: 0, message: "" });
            setLiveStatusBadge(prevBadge);
            if (state.liveSessionId && prevStatusText && el("liveStatusMessage")) {
              el("liveStatusMessage").textContent = prevStatusText;
            }
            if (launchedFromHome && !opts.youtubePlayback && typeof window !== "undefined") {
              window.__snapYoutubeHome?.enter?.({ pausePlayback: false });
            } else if (wasPlayingBefore && state.liveSessionId) {
              try {
                el("liveVideo")?.play?.().catch?.(() => {});
              } catch {}
            }
            return;
          }
        }

        el("playerVideoPath").value = resolvedPath;
        if (isYtTarget && mediaMeta?.title) {
          recordRecentTitle(resolvedPath, mediaMeta.title);
        }
        syncPlayerPathDisplay();
        if (state.liveVideoPath !== resolvedPath && state.liveVideoPath !== cleanPath) {
          rebuildLiveTranscript([]);
        }
        await stopLiveSession(true, { preserveBootUi: isYtTarget });
        if (loadToken !== state.liveLoadToken || opts.signal?.aborted) {
          return;
        }

        const buildNativeDubStartOpts = (track, { preferTargetSubtitle = false, hasSourceCaps = false } = {}) => {
          const nativeMeta = activateYoutubeNativeDubPlayback(resolvedPath, mediaMeta, track, {
            skipPlay: true,
            loadToken,
          });
          const langBase = String(track?.lang_base || track?.lang || "ko").split("-")[0].trim().toLowerCase() || "ko";
          shouldAutoPlayAfterNative = true;
          return {
            mediaMeta: nativeMeta,
            loadToken,
            initialStartSec: requestedStartSec,
            preserveNativeDubAudio: true,
            audioMode: `yt_dub:${langBase}`,
            sourceOverride: preferTargetSubtitle ? "sidecar" : hasSourceCaps ? "sidecar" : "asr",
            preferTargetSubtitle,
            allowAutoCaptions: true,
            ignoreSavedState: false,
            skipSavedRestore: true,
          };
        };

        if (choiceAction === "resume") {
          const resumeDubTrack = autoPlan?.savedDubTrack || null;
          if (resumeDubTrack) {
            const nativeMeta = activateYoutubeNativeDubPlayback(resolvedPath, mediaMeta, resumeDubTrack, {
              skipPlay: true,
              loadToken,
              preserveSubtitleBar: true,
            });
            const dubLang = String(resumeDubTrack.lang_base || resumeDubTrack.lang || "ko").split("-")[0].trim().toLowerCase() || "ko";
            shouldAutoPlayAfterNative = true;
            startSessionOpts = {
              mediaMeta: nativeMeta,
              loadToken,
              initialStartSec: requestedStartSec,
              preserveNativeDubAudio: true,
              audioMode: `yt_dub:${dubLang}`,
              ignoreSavedState: false,
              skipSavedRestore: false,
              resumeStateKey: mediaMeta?.saved_state?.state_key || "",
            };
          } else {
            state.livePlaybackToken = (state.livePlaybackToken || 0) + 1;
            attachLiveVideo(resolvedPath, mediaMeta);
            startSessionOpts = {
              mediaMeta,
              loadToken,
              initialStartSec: requestedStartSec,
              ignoreSavedState: false,
              skipSavedRestore: false,
              resumeStateKey: mediaMeta?.saved_state?.state_key || "",
            };
          }
        } else if (creatorChoices) {
          if (choiceAction === "creator_dub_ai_sub" && creatorChoices.matchedDub) {
            startSessionOpts = buildNativeDubStartOpts(creatorChoices.matchedDub, {
              preferTargetSubtitle: false,
              hasSourceCaps: creatorChoices.hasSourceCaptions,
            });
          } else if (choiceAction === "creator") {
            if (creatorChoices.matchedDub && (creatorChoices.matchedOfficialSub || creatorChoices.matchedAutoTargetSub)) {
              startSessionOpts = buildNativeDubStartOpts(creatorChoices.matchedDub, {
                preferTargetSubtitle: true,
              });
            } else if (creatorChoices.matchedDub) {
              startSessionOpts = buildNativeDubStartOpts(creatorChoices.matchedDub, {
                preferTargetSubtitle: false,
                hasSourceCaps: creatorChoices.hasSourceCaptions,
              });
            } else if (creatorChoices.matchedOfficialSub) {
              state.livePlaybackToken = (state.livePlaybackToken || 0) + 1;
              attachLiveVideo(resolvedPath, mediaMeta);
              startSessionOpts = {
                mediaMeta,
                loadToken,
                initialStartSec: requestedStartSec,
                sourceOverride: "sidecar",
                preferTargetSubtitle: true,
                allowAutoCaptions: true,
                ignoreSavedState: false,
                skipSavedRestore: true,
              };
            }
          } else {
            state.livePlaybackToken = (state.livePlaybackToken || 0) + 1;
            attachLiveVideo(resolvedPath, mediaMeta);
            startSessionOpts = {
              mediaMeta,
              loadToken,
              initialStartSec: requestedStartSec,
              sourceOverride: creatorChoices.matchedOfficialSub ? "asr" : "",
              ignoreSavedState: false,
              skipSavedRestore: Boolean(creatorChoices.matchedOfficialSub),
            };
          }
        } else {
          state.livePlaybackToken = (state.livePlaybackToken || 0) + 1;
          if (opts.prepareYoutubeHandoff) {
            el("playerWorkspace")?.classList.add("is-handoff-staging");
          }
          attachLiveVideo(resolvedPath, mediaMeta);
          startSessionOpts = {
            mediaMeta,
            loadToken,
            initialStartSec: requestedStartSec,
            ...(opts.sourceOverride ? { sourceOverride: opts.sourceOverride } : {}),
            ...(typeof opts.preferTargetSubtitle === "boolean"
              ? { preferTargetSubtitle: opts.preferTargetSubtitle }
              : {}),
            ...(opts.sourceLangOverride ? { sourceLangOverride: opts.sourceLangOverride } : {}),
            ...(opts.targetLangOverride ? { targetLangOverride: opts.targetLangOverride } : {}),
            ...(opts.customSubtitlePath ? { customSubtitlePath: opts.customSubtitlePath } : {}),
            ...(opts.customSubtitleName ? { customSubtitleName: opts.customSubtitleName } : {}),
            ...(opts.resumeStateKey ? { resumeStateKey: opts.resumeStateKey } : {}),
            ...(typeof opts.ignoreSavedState === "boolean"
              ? { ignoreSavedState: opts.ignoreSavedState }
              : {}),
            ...(typeof opts.skipSavedRestore === "boolean"
              ? { skipSavedRestore: opts.skipSavedRestore }
              : {}),
            ...(typeof opts.skipModelReadyCheck === "boolean"
              ? { skipModelReadyCheck: opts.skipModelReadyCheck }
              : {}),
          };
        }
      } finally {
        if (loadToken === state.liveLoadToken) {
          state.liveResolving = false;
          syncPlayerWorkAction();
        }
      }
      if (loadToken !== state.liveLoadToken || !startSessionOpts || opts.signal?.aborted) {
        return;
      }

      if (opts.prepareYoutubeHandoff) {
        const requiresSubtitles = Boolean((el("liveOverlayEnabled")?.checked ?? true) || el("liveTtsEnabled")?.checked);
        const ytPlayback = opts.youtubePlayback || null;
        const targetBase = resolveYoutubeTargetLangBase(mediaMeta);
        const ytCapLang = String(ytPlayback?.captionTrack?.languageCode || "").split("-")[0].trim().toLowerCase();
        const ytAudioLang = String(ytPlayback?.audioTrack?.languageCode || "").split("-")[0].trim().toLowerCase();
        const ytWatchedTargetSub = Boolean(ytPlayback?.captionsOn && ytCapLang && ytCapLang === targetBase);
        const ytWatchedSourceSub = Boolean(ytPlayback?.captionsOn && ytCapLang && ytCapLang !== targetBase);
        const matchedOfficialSub = findMatchingYoutubeOfficialSub(mediaMeta);
        const matchedAutoTargetSub = ytWatchedTargetSub ? findMatchingYoutubeAutoTargetSub(mediaMeta) : null;
        const useOfficialSubtitle = Boolean(
          (el("playerPreferSubtitles")?.checked || ytWatchedTargetSub) &&
          (matchedOfficialSub || matchedAutoTargetSub) &&
          !mediaMeta?.saved_state?.has_user_edits
        );
        const ttsOn = Boolean(el("liveTtsEnabled")?.checked);
        const matchedYtDub = (!ttsOn && ytAudioLang && ytAudioLang === targetBase)
          ? findMatchingYoutubeDubTrack(mediaMeta)
          : null;
        if (matchedYtDub) {
          activateYoutubeNativeDubPlayback(resolvedPath, mediaMeta, matchedYtDub, {
            skipPlay: true,
            loadToken,
          });
        }
        state.liveHandoffAudio = { phase: "staging", positionSec: null, firstDubComplete: false, vocalSuppressionLatched: false };
        const started = await startLiveSession({
          ...startSessionOpts,
          youtubePlayback: opts.youtubePlayback,
          stageYoutubeHandoff: true,
          handoffSignal: opts.signal,
          ...(matchedYtDub ? { preserveNativeDubAudio: true } : {}),
          ...(ytWatchedSourceSub && !startSessionOpts.sourceLangOverride ? { sourceLangOverride: ytCapLang } : {}),
          ...(requiresSubtitles ? {} : { skipModelReadyCheck: true }),
          ...(useOfficialSubtitle ? {
            sourceOverride: "sidecar",
            preferTargetSubtitle: true,
            allowAutoCaptions: Boolean(matchedAutoTargetSub && !matchedOfficialSub),
            skipSavedRestore: true,
          } : {}),
        });
        if ((!started && requiresSubtitles) || loadToken !== state.liveLoadToken) {
          if (loadToken === state.liveLoadToken) {
            state.liveHandoffAudio = null;
            hideYouTubeBootOverlay();
          }
          return false;
        }
        const sessionId = state.liveSessionId;
        let cutover = null;
        try {
          if (!opts.signal?.aborted) {
            cutover = await opts.prepareYoutubeHandoff({
              video: el("liveVideo"),
              audio: state.livePairedAudioActive ? el("livePairedAudio") : null,
              getAudio: () => (state.livePairedAudioActive ? el("livePairedAudio") : null),
              loadToken,
              requiresSubtitles,
            });
          }
          return Boolean(cutover);
        } finally {
          if (loadToken === state.liveLoadToken) {
            hideYouTubeBootOverlay();
            if (!cutover) {
              el("playerWorkspace")?.classList.remove("is-handoff-staging");
              state.liveHandoffAudio = null;
              if (sessionId && state.liveSessionId === sessionId) await stopLiveSession(true);
            }
          }
        }
      }

      const started = await startLiveSession({
        ...startSessionOpts,
        youtubePlayback: opts.youtubePlayback,
      });
      if (shouldAutoPlayAfterNative && !opts.youtubePlayback && loadToken === state.liveLoadToken) {
        el("liveVideo")?.play().catch(() => {});
      }
      if (autoPlan && started && loadToken === state.liveLoadToken && !opts.youtubePlayback) {
        showAutoPolicyChip?.(autoPlan, { mediaMeta, resolvedPath });
      }
      return started;
    }

    return {
      YOUTUBE_LANG_LABELS,
      parseYouTubeStartSec,
      resolveYoutubeTargetLangBase,
      findYoutubeDubTrackByLang,
      findMatchingYoutubeDubTrack,
      findMatchingYoutubeOfficialSub,
      findMatchingYoutubeAutoTargetSub,
      getYoutubeTrackPolicy,
      inspectYoutubeCreatorChoices,
      resolveYoutubeAutoTrackPlan,
      promptYoutubeCreatorMediaChoice,
      activateYoutubeNativeDubPlayback,
      deactivateYoutubeNativeDubPlayback,
      loadAndStartLiveVideo,
    };
  }

  window.SnapPlayerMediaSession = {
    YOUTUBE_LANG_LABELS,
    createController,
  };
})();
