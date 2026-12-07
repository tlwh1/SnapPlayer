(function (root) {
  "use strict";

  const DEFAULT_TEST_TEXT = "안녕하세요, 실시간 한국어 더빙 테스트 목소리입니다.";
  const DEFAULT_TEST_TEXT_BY_LANG = {
    ko: "안녕하세요, 실시간 한국어 더빙 테스트 목소리입니다.",
    en: "Hello, this is a real-time English AI dubbing test voice.",
    ja: "こんにちは、リアルタイム日本語AI吹き替えのテスト音声です。",
    zh: "你好，这是实时中文AI配音测试语音。",
    es: "Hola, esta es una prueba de doblaje con inteligencia artificial en español.",
    fr: "Bonjour, ceci est un test de doublage vocal en français.",
    de: "Hallo, dies ist ein Test für die deutsche KI-Synchronisation.",
  };
  const PRE_SCHEDULE_SEC = 0.095;
  const NO_CLIP_LATE_TOLERANCE_SEC = 0.12;
  // WebAudio playbackRate는 음정(피치)이 함께 변하므로 1.035x(+0.59반음 미만) 이내로 제한해 음정 왜곡을 차단
  const MAX_PITCH_SAFE_MULTIPLIER = 1.035;

  function getSegmentSyncStart(seg, subtitleOffsetSec = 0, useDubbingPlan = true) {
    const off = Number(subtitleOffsetSec || 0);
    const onset = (useDubbingPlan ? seg?.dubbingStartSec : null) ?? seg?.speech_onset_sec;
    const raw =
      onset !== undefined && onset !== null && Number.isFinite(Number(onset))
        ? Number(onset)
        : Number(seg?.start_sec || 0);
    return raw + off;
  }

  // A freshly translated text has a new clip key but is still the same playback cue.
  function getCuePlaybackKey(seg, idx) {
    return String(seg?.index ?? idx);
  }

  function normalizeSegmentText(rawText) {
    return String(rawText || "")
      .replace(/\r\n/g, " ")
      .replace(/\n/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function resolveSegmentTtsText(segments, index, subtitleOffsetSec = 0) {
    if (!Array.isArray(segments) || index < 0 || index >= segments.length) return "";
    const seg = segments[index];
    let baseText = normalizeSegmentText(seg?.dub_text || seg?.translated_text || seg?.source_text || "");
    if (seg?.source_lang === "ja" && /[가-힣][:：]\s/.test(baseText)) {
      // Japanese conversational transcripts sometimes prefix each turn with a single
      // kana. Only suppress a translated label when nearby turns corroborate it.
      const labels = new Map();
      for (const cue of segments.slice(Math.max(0, index - 12), index + 13)) {
        const kana = /^([ァ-ヶ])(?=[ぁ-ん一-龯])/u.exec((cue.source_text || "").trim())?.[1];
        const label = /^([가-힣])[:：]\s/u.exec((cue.translated_text || "").trim())?.[1];
        if (kana && label && cue.source_lang === "ja") {
          const key = kana + label;
          labels.set(key, (labels.get(key) || 0) + 1);
        }
      }
      const verified = [...labels].filter(([, count]) => count >= 2).map(([key]) => key);
      if (verified.length >= 2 && new Set(verified.map(key => key[0])).size === verified.length &&
          new Set(verified.map(key => key[1])).size === verified.length) {
        baseText = baseText.replace(/(^|\s)([가-힣])[:：]\s+/gu, (whole, space, label) =>
          verified.some(key => key[1] === label && (seg.source_text || "").includes(key[0])) ? space : whole
        ).trim();
      }
    }
    if (!baseText || index + 1 >= segments.length) return baseText;

    const nextSeg = segments[index + 1];
    const srcText = normalizeSegmentText(seg?.source_text || "");
    if (!srcText || !seg?.translated_text) return baseText;
    // 원문이 문장 부호 없이 이어지는 미완결 절인데 번역 끝에만 마침표가 붙은 채 바로 다음 대사가 이어지면
    // TTS 종결 하강 억양을 줄여 자연스럽게 이어 발음되도록 끝 마침표를 쉼표로 완화한다.
    if (/[.?!。！？…]$/.test(srcText)) return baseText;
    if (!baseText.endsWith(".") || baseText.endsWith("..")) return baseText;

    const sameSpk = !seg?.speaker || !nextSeg?.speaker || seg.speaker === nextSeg.speaker;
    if (!sameSpk) return baseText;

    const off = Number(subtitleOffsetSec || 0);
    const startSec = getSegmentSyncStart(seg, off, false);
    const endSec = Math.max(startSec + 0.05, Number(seg?.end_sec || 0) + off);
    const nextStart = getSegmentSyncStart(nextSeg, off, false);
    const gapSec = nextStart - endSec;
    const segDur = endSec - startSec;
    const isShortTail = segDur < 1.5 || baseText.split(" ").length <= 4;
    if (isShortTail && gapSec >= -0.05 && gapSec <= 0.25) {
      return `${baseText.slice(0, -1)},`;
    }
    return baseText;
  }

  function joinKoreanDubbingCues(rows, mayJoin) {
    const joined = [];
    for (let i = 0; i < rows.length; i += 1) {
      let cur = rows[i];
      const curManualDub = Boolean(cur && cur.dub_text && !cur.dub_text_auto);
      if (!cur || !cur.source_text || !cur.translated_text || curManualDub ||
          normalizeTtsLang(cur.target_lang) !== "ko") {
        joined.push(cur);
        continue;
      }
      const contIndices = [];
      let mergedCount = 0;
      while (mergedCount < 2 && i + 1 < rows.length) {
        const next = rows[i + 1];
        const spkMismatch = (cur?.speaker || next?.speaker) && cur?.speaker !== next?.speaker;
        const nextManualDub = Boolean(next && next.dub_text && !next.dub_text_auto);
        if (!next || spkMismatch ||
            cur.speaker_gender !== next.speaker_gender || cur.voice_id !== next.voice_id ||
            !next.source_text || !next.translated_text ||
            nextManualDub || cur.source_lang !== next.source_lang ||
            normalizeTtsLang(next.target_lang) !== "ko") {
          break;
        }
        const firstText = mergedCount === 0
          ? (cur.dub_text_auto ? normalizeSegmentText(cur.translated_text) : resolveSegmentTtsText(rows, i))
          : normalizeSegmentText(cur.translated_text);
        const nextText = next.dub_text_auto
          ? normalizeSegmentText(next.translated_text)
          : resolveSegmentTtsText(rows, i + 1);
        const firstStart = getSegmentSyncStart(cur, 0, false);
        const nextStart = getSegmentSyncStart(next, 0, false);
        const gap = nextStart - Number(cur.end_sec);
        const span = Number(next.end_sec) - firstStart;
        const nextBoundary = rows[i + 2] ? getSegmentSyncStart(rows[i + 2], 0, false) : Infinity;
        const firstSource = normalizeSegmentText(cur.source_text);
        const nextSource = normalizeSegmentText(next.source_text);
        const nextDur = Math.max(0, Number(next.end_sec) - nextStart);
        const isShortContFrag = nextDur <= 1.25 && nextSource.split(" ").length <= 4;
        const koClauseEndRe = /[가-힣](?:는데|건데|던데|면서|며|고|서|면|지만|으나|니까|기에|도록|자면|거나|든지|거든|거든요|죠|보다|처럼|위해|대해|통해|안에|밖에|속에|에|의|을|를|은|는|이|가|로|으로|와|과)[,， ]*$/u;
        const koCommaCont = /[,，]\s*$/u.test(firstText) && !/[.!?。！？…]["'”’」』)]*$/u.test(firstSource);
        const continuesClause = !/[.!?。！？…]["'”’」』)]*$/u.test(firstSource)
          && !/[.!?。！？…]["'”’」』)]*$/u.test(firstText)
          && (koClauseEndRe.test(firstText)
            || koCommaCont
            || /^[a-z]/u.test(nextSource)
            || isShortContFrag);
        const maxSpan = mergedCount === 0 ? 6.6 : 7.4;
        const maxChars = mergedCount === 0 ? 150 : 165;
        const maxGapAllowed = (koClauseEndRe.test(firstText) || koCommaCont)
          ? 0.45
          : 0.18;
        if (!continuesClause || !/[가-힣]/u.test(firstText) || !/[가-힣]/u.test(nextText) ||
            /^[[(（【]/u.test(firstText) || /^[[(（【]/u.test(nextText) ||
            nextStart <= firstStart || !(gap >= -0.03 && gap <= maxGapAllowed) ||
            !(Number(next.end_sec) > Number(cur.end_sec) && span >= 0.9 && span <= maxSpan) ||
            nextBoundary < Number(next.end_sec) - 0.03 || firstText.length + nextText.length > maxChars ||
            !mayJoin(cur, next)) {
          break;
        }
        const bridge = /(?:요|니다|죠)$/u.test(firstText)
          ? `${firstText},`
          : /[,，]$/u.test(firstText) && gap <= 0.08 && !/(?:요|니다|죠)[,，]$/u.test(firstText)
            ? firstText.slice(0, -1)
            : firstText;
        contIndices.push(next.index);
        cur = {
          ...cur,
          source_text: `${firstSource} ${nextSource}`,
          translated_text: `${bridge} ${nextText}`,
          dub_text: "",
          dub_text_auto: false,
          end_sec: next.end_sec,
          dubbingContinuationIndex: contIndices[0],
          dubbingContinuationIndices: contIndices.slice(),
        };
        i += 1;
        mergedCount += 1;
      }
      joined.push(cur);
    }
    return joined;
  }

  // Backward pass reserves speaking time for later cues. The forward pass uses only
  // that slack, so the first cue of each speaker turn stays on its original onset.
  function planDubbingTimeline(segments, speed = 1.08) {
    const result = segments.slice();
    const guard = 0.06;
    const syllablesPerSecond = 5.5 * Math.max(0.5, Number(speed) || 1.08);
    function speechDemand(seg) {
      if (!seg?.speaker || !seg.translated_text || (seg.target_lang && normalizeTtsLang(seg.target_lang) !== "ko")) return 0;
      // Very short clauses use the existing comma/continuous-speech fit.
      if (!(Number(seg.end_sec) - getSegmentSyncStart(seg) >= 0.45)) return 0;
      const syllables = seg.translated_text.match(/[가-힣]/g);
      return syllables ? Math.max(0.45, syllables.length / syllablesPerSecond + 0.12) : 0;
    }
    for (let first = 0; first < segments.length;) {
      const needs = [speechDemand(segments[first])];
      let end = first + 1;
      while (needs[0] && end < segments.length) {
        const prev = segments[end - 1];
        const next = segments[end];
        const gap = getSegmentSyncStart(next) - Number(prev.end_sec);
        const need = speechDemand(next);
        if (!need || prev.dubbingContinuationIndex != null || next.dubbingContinuationIndex != null ||
            next.speaker !== prev.speaker || next.voice_id !== prev.voice_id ||
            next.speaker_gender !== prev.speaker_gender || !Number.isFinite(gap) ||
            gap < -0.10 || gap > 0.35 || getSegmentSyncStart(next) <= getSegmentSyncStart(prev)) break;
        needs.push(need);
        end++;
      }
      if (end - first > 1) {
        const slack = new Array(needs.length);
        const limit = new Array(needs.length + 1).fill(0);
        let tailRoom = 0;
        for (let j = needs.length - 1; j >= 0; j--) {
          const idx = first + j;
          const seg = segments[idx];
          const onset = getSegmentSyncStart(seg);
          const cueEnd = Number(seg.end_sec);
          const nextStart = idx + 1 < segments.length ? getSegmentSyncStart(segments[idx + 1]) : cueEnd;
          const boundary = j + 1 < needs.length ? nextStart : Math.min(nextStart, cueEnd + 0.35);
          if (j === needs.length - 1) tailRoom = Math.max(0, boundary - cueEnd);
          slack[j] = boundary - onset - guard - needs[j];
          limit[j] = Math.max(0, Math.min(0.35, cueEnd - onset - 0.45, slack[j] + limit[j + 1]));
        }
        let delay = 0;
        for (let j = 0; j < needs.length; j++) {
          const nextDelay = Math.min(limit[j + 1], Math.max(0, delay - slack[j]));
          if (delay > 0 || nextDelay > 0) {
            const seg = segments[first + j];
            const start = getSegmentSyncStart(seg);
            const originalDuration = Number(seg.end_sec) - start;
            const tailUsed = j === needs.length - 1
              ? Math.min(tailRoom, Math.max(0, needs[j] + guard + delay - originalDuration)) : 0;
            result[first + j] = {
              ...seg,
              dubbingStartSec: start + delay,
              dubbingTargetSec: Math.max(0.45, originalDuration + nextDelay + tailUsed - delay),
            };
          }
          delay = nextDelay;
        }
      }
      first = end;
    }
    return result;
  }

  function estimateSegmentSpeechSec(seg, speed = 1.08) {
    if (!seg) return 0;
    const raw = normalizeSegmentText(seg.dub_text || seg.translated_text || seg.source_text || "");
    if (!raw || /^[\[(（【][^\]）)】]*[\])）】]$/.test(raw)) return 0;
    const spd = Math.max(0.5, Number(speed) || 1.08);
    const koCount = (raw.match(/[가-힣]/g) || []).length;
    const cjkCount = (raw.match(/[\u3040-\u30ff\u4e00-\u9fff]/g) || []).length;
    const alnumCount = (raw.match(/[A-Za-z0-9]/g) || []).length;
    if (koCount > 0) {
      return Math.max(0.45, (koCount + alnumCount * 0.72) / (5.4 * spd) + 0.14);
    }
    if (cjkCount > 0) {
      return Math.max(0.45, (cjkCount + alnumCount * 0.72) / (4.8 * spd) + 0.14);
    }
    if (alnumCount > 0) {
      return Math.max(0.45, alnumCount / (12.0 * spd) + 0.14);
    }
    return 0;
  }

  function applyOverflowSlackBorrowing(segments, speed = 1.08) {
    if (!Array.isArray(segments) || segments.length < 2) return Array.isArray(segments) ? segments.slice() : [];
    const result = segments.slice();
    for (let i = 0; i < result.length - 1; i += 1) {
      const seg = result[i];
      const next = result[i + 1];
      if (!seg || !next) continue;
      if (seg.dubbingTargetSec != null || next.dubbingStartSec != null || next.dubbingTargetSec != null) continue;
      if (seg.dubbingContinuationIndex != null || next.dubbingContinuationIndex != null) continue;
      const sameSpkOrUnlabeled = (!seg.speaker && !next.speaker) || (seg.speaker && seg.speaker === next.speaker);
      if (!sameSpkOrUnlabeled || seg.voice_id !== next.voice_id || seg.speaker_gender !== next.speaker_gender) continue;

      const onset = getSegmentSyncStart(seg, 0);
      const cueEnd = Number(seg.end_sec || 0);
      const nextStart = getSegmentSyncStart(next, 0);
      const nextCueEnd = Number(next.end_sec || 0);
      const gap = nextStart - cueEnd;
      if (!Number.isFinite(gap) || nextStart <= onset || gap < -0.05 || gap > 0.35) continue;
      if (cueEnd - onset < 0.45) continue;

      const curSpan = Math.max(0.45, nextStart - onset - 0.06);
      const segNeed = estimateSegmentSpeechSec(seg, speed);
      if (!(segNeed > Math.max(1.10, curSpan) * 1.25)) continue;

      const next2 = i + 2 < result.length ? result[i + 2] : null;
      const nextRoomEnd = next2
        ? Math.max(nextCueEnd, getSegmentSyncStart(next2, 0) - 0.06)
        : nextCueEnd + 0.35;
      const nextNeed = estimateSegmentSpeechSec(next, speed) || Math.max(0.45, (nextCueEnd - nextStart) * 0.85);
      const spare = nextRoomEnd - nextStart - 0.08 - nextNeed;
      if (spare < 0.20) continue;

      const borrow = Math.min(0.95, spare * 0.78, Math.max(0, segNeed - curSpan + 0.08));
      if (borrow < 0.15) continue;
      const remainingNextRoom = nextRoomEnd - (nextStart + borrow);
      if (remainingNextRoom < Math.max(0.55, nextNeed + 0.06)) continue;

      const roundedBorrow = Math.round(borrow * 1000) / 1000;
      result[i] = {
        ...seg,
        dubbingTargetSec: Math.round((curSpan + roundedBorrow) * 1000) / 1000,
      };
      result[i + 1] = {
        ...next,
        dubbingStartSec: Math.round((nextStart + roundedBorrow) * 1000) / 1000,
        dubbingTargetSec: Math.round(Math.max(0.55, remainingNextRoom) * 1000) / 1000,
      };
    }
    return result;
  }

  function computeSlotMaxDuration(segments, index, subtitleOffsetSec = 0) {
    if (!Array.isArray(segments) || index < 0 || index >= segments.length) return 0;
    const seg = segments[index];
    const off = Number(subtitleOffsetSec || 0);
    const startSec = getSegmentSyncStart(seg, off);
    const endSec = Number(seg?.end_sec || 0) + off;
    const rawSegDur = Math.max(0.05, endSec - startSec);
    const segDur = Math.max(0.6, rawSegDur);
    const nextSeg = index + 1 < segments.length ? segments[index + 1] : null;
    if (nextSeg) {
      const nextStart = getSegmentSyncStart(nextSeg, off);
      const nextEnd = Math.max(nextStart + 0.4, Number(nextSeg?.end_sec || 0) + off);
      const gapUntilNext = nextStart - startSec - 0.06;
      const sameSpk = !seg?.speaker || !nextSeg?.speaker || seg.speaker === nextSeg.speaker;
      const nextGap = nextStart - endSec;
      if (gapUntilNext > 0.45) {
        if (gapUntilNext < 1.45 && sameSpk && nextGap >= -0.05 && nextGap <= 0.35) {
          const curNeed = estimateSegmentSpeechSec(seg, 1.08);
          if (curNeed > gapUntilNext * 1.30) {
            const next2 = index + 2 < segments.length ? segments[index + 2] : null;
            const nextRoomEnd = next2
              ? Math.max(nextEnd, getSegmentSyncStart(next2, off) - 0.06)
              : nextEnd + 0.35;
            const nextNeed = estimateSegmentSpeechSec(nextSeg, 1.08) || Math.max(0.45, (nextEnd - nextStart) * 0.85);
            const spareNext = Math.max(0, nextRoomEnd - nextStart - 0.08 - nextNeed);
            if (spareNext >= 0.20) {
              const expanded = gapUntilNext + Math.min(0.85, spareNext * 0.70);
              return Math.round(Math.min(20.0, Math.max(gapUntilNext, expanded)) * 100) / 100;
            }
            if (rawSegDur < 1.0 && nextEnd - startSec >= 1.8) {
              const continuousFloor = Math.min(1.15, (nextEnd - startSec - 0.06) * 0.42);
              return Math.round(Math.min(20.0, Math.max(gapUntilNext, continuousFloor)) * 100) / 100;
            }
          }
        }
        // 다음 자막까지 공백 여유가 있으면 실제 음성 끝시간(end_sec)에 맞춰 억지로 압축하지 않음
        return Math.round(Math.min(20.0, Math.max(0.6, gapUntilNext)) * 100) / 100;
      }
      let tightCap = Math.min(Math.max(1.2, segDur * 1.25), Math.max(0.6, nextStart - startSec - 0.02));
      if (rawSegDur < 1.0 && sameSpk && nextGap >= -0.05 && nextGap <= 0.25 && nextEnd - startSec >= 1.8) {
        // 초단편 미완결 조각이 다음 대사와 밀착해 있을 때 0.6초 초고속 압축 대신 자연 발화 여유(~1.10초)를 확보
        const continuousFloor = Math.min(1.10, (nextEnd - startSec - 0.06) * 0.45);
        tightCap = Math.max(tightCap, continuousFloor);
      }
      return Math.round(Math.min(20.0, Math.max(0.6, tightCap)) * 100) / 100;
    }
    // 스트리밍 배치 마지막 세그먼트는 nextSeg 도착 전 과대 합성을 막기 위해 1.02배 이내로 제한
    const tailCap = Math.max(0.85, segDur * 1.02);
    return Math.round(Math.min(20.0, Math.max(0.6, tailCap)) * 100) / 100;
  }

  function computePlaybackSlotEnd(segments, index, subtitleOffsetSec = 0) {
    if (!Array.isArray(segments) || index < 0 || index >= segments.length) return 0;
    const seg = segments[index];
    const startSec = getSegmentSyncStart(seg, subtitleOffsetSec);
    const segEnd = Math.max(startSec + 0.4, Number(seg?.end_sec || 0) + Number(subtitleOffsetSec || 0));
    const nextSeg = index + 1 < segments.length ? segments[index + 1] : null;
    if (!nextSeg) return segEnd;
    const nextStart = getSegmentSyncStart(nextSeg, subtitleOffsetSec);
    const safeNextBoundary = nextStart - 0.06;
    if (safeNextBoundary > startSec + 0.4) {
      return safeNextBoundary;
    }
    return segEnd;
  }

  function computeTtsContiguousReadyUntil(
    segments,
    isSegmentReadyFn,
    currentTime = 0,
    subtitleOffsetSec = 0,
    resolveTextFn = resolveSegmentTtsText
  ) {
    const cur = Math.max(0, Number(currentTime || 0));
    if (!Array.isArray(segments) || !segments.length) return cur;
    const off = Number(subtitleOffsetSec || 0);
    let readyUntil = cur;
    for (let i = 0; i < segments.length; i += 1) {
      const seg = segments[i];
      const sStart = getSegmentSyncStart(seg, off);
      const sEnd = Math.max(sStart + 0.4, Number(seg?.end_sec || 0) + off);
      if (sEnd <= cur) continue;
      const text = resolveTextFn(segments, i, off);
      if (!text) {
        readyUntil = Math.max(readyUntil, sEnd);
        continue;
      }
      if (isSegmentReadyFn(seg, i, text)) {
        readyUntil = Math.max(readyUntil, sEnd);
      } else {
        if (sStart > readyUntil) {
          // 정상 무음 구간은 누락으로 취급하지 않고 다음 미합성 대사 시작점까지 준비된 것으로 계산
          readyUntil = sStart;
        }
        break;
      }
    }
    return Number(readyUntil.toFixed(3));
  }

  function findActiveSegmentIndex(segments, timeSec, subtitleOffsetSec = 0, tailGraceSec = 0.2) {
    if (!Array.isArray(segments) || !segments.length) return -1;
    const t = Number(timeSec);
    if (!Number.isFinite(t)) return -1;
    const off = Number(subtitleOffsetSec || 0);
    const grace = Number.isFinite(Number(tailGraceSec)) ? Math.max(0.2, Number(tailGraceSec)) : 0.2;

    let lo = 0;
    let hi = segments.length - 1;
    let candidate = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const sStart = getSegmentSyncStart(segments[mid], off);
      if (sStart <= t + 0.04) {
        candidate = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    if (candidate < 0) return -1;
    const seg = segments[candidate];
    const sStart = getSegmentSyncStart(seg, off);
    const sEnd = Math.max(sStart + 0.4, Number(seg?.end_sec || 0) + off);
    if (t >= sStart - 0.04 && t <= sEnd + grace) {
      return candidate;
    }
    return -1;
  }

  function selectPrefetchIndices(
    segments,
    timeSec,
    lookaheadSec = 24,
    subtitleOffsetSec = 0,
    maxCount = 6
  ) {
    if (!Array.isArray(segments) || !segments.length) return [];
    const t = Number(timeSec) || 0;
    const off = Number(subtitleOffsetSec || 0);
    const horizon = t + Math.max(3, Number(lookaheadSec) || 24);
    const out = [];

    for (let i = 0; i < segments.length; i += 1) {
      const seg = segments[i];
      const sStart = getSegmentSyncStart(seg, off);
      const sEnd = Number(seg?.end_sec || 0) + off;
      if (sEnd < t - 0.5) continue;
      if (sStart > horizon) break;
      const txt = normalizeSegmentText(seg?.translated_text || seg?.source_text || "");
      if (!txt) continue;
      out.push(i);
      if (out.length >= maxCount) break;
    }
    return out;
  }

  function assessInitialDubReadiness(
    segments,
    hasClipFn,
    playheadSec = 0,
    subtitleOffsetSec = 0,
    sessionStatus = "running",
    silenceBypassLeadSec = 2.5
  ) {
    const t = Math.max(0, Number(playheadSec || 0));
    const off = Number(subtitleOffsetSec || 0);
    const st = String(sessionStatus || "running").toLowerCase();
    if (!Array.isArray(segments) || !segments.length) {
      if (st === "completed" || st === "failed" || st === "cancelled") {
        return { ready: true, reason: "session_ended_empty", targetIndex: -1 };
      }
      return { ready: false, reason: "awaiting_subtitles", targetIndex: -1 };
    }

    let firstSpeechIdx = -1;
    for (let i = 0; i < segments.length; i += 1) {
      const seg = segments[i];
      const text = resolveSegmentTtsText(segments, i, off);
      if (!text) continue;
      const segEnd = Math.max(getSegmentSyncStart(seg, off) + 0.3, Number(seg?.end_sec || 0) + off);
      if (segEnd < t + 0.15) continue;
      firstSpeechIdx = i;
      break;
    }

    if (firstSpeechIdx < 0) {
      return {
        ready: st === "completed" || st === "failed" || st === "cancelled",
        reason: st === "completed" ? "no_speech_segments" : "awaiting_upcoming_speech",
        targetIndex: -1,
      };
    }

    const firstSeg = segments[firstSpeechIdx];
    const firstStart = getSegmentSyncStart(firstSeg, off);
    if (firstStart - t > Math.max(0.5, Number(silenceBypassLeadSec || 2.5))) {
      return { ready: true, reason: "initial_silence", targetIndex: firstSpeechIdx };
    }

    const text = resolveSegmentTtsText(segments, firstSpeechIdx, off);
    const clipReady = typeof hasClipFn === "function" ? Boolean(hasClipFn(firstSeg, firstSpeechIdx, text)) : false;
    return clipReady
      ? { ready: true, reason: "first_dub_ready", targetIndex: firstSpeechIdx }
      : { ready: false, reason: "awaiting_first_dub", targetIndex: firstSpeechIdx };
  }

  function resolveEngineClosedLoopProfile(engineId = "supertonic", opts = {}) {
    const norm = normalizeEngineId(engineId || "supertonic");
    const baseSpeed = Math.max(0.75, Math.min(1.55, Number(opts?.baseSpeed || 1.08)));
    const isIsochronous = Boolean(opts?.isochronousMode ?? opts?.isochronous);
    const isGpu = norm === "qwen3" || norm === "qwen3_clone";
    const supportsNativeSpeed = !isGpu;
    const nativeSpeedCap = supportsNativeSpeed ? 1.58 : null;
    const wsolaStretchCap = 1.42;
    const headerCap = Number(opts?.effectiveSpeedCap);
    const effectiveSpeedCap =
      Number.isFinite(headerCap) && headerCap > 0.8
        ? Number(headerCap.toFixed(3))
        : supportsNativeSpeed
          ? nativeSpeedCap
          : Number(Math.min(1.78, Math.max(1.58, baseSpeed * 1.65)).toFixed(3));
    const requiredRatioCap = isIsochronous
      ? wsolaStretchCap
      : Number((effectiveSpeedCap / baseSpeed).toFixed(3));
    return {
      engineId: norm,
      closedLoopEligible: norm === "supertonic" || norm === "indextts2",
      supportsNativeSpeed,
      nativeSpeedCap,
      wsolaStretchCap,
      isIsochronous,
      effectiveSpeedCap,
      requiredRatioCap,
    };
  }

  function computeClosedLoopRequiredSlackSec(opts = {}) {
    const minFloorSec = Math.max(1.2, Number(opts?.minFloorSec ?? 1.2));
    const percentile = (arr, q, fallbackMs) => {
      const valid = Array.isArray(arr)
        ? arr.map((v) => Number(v)).filter((v) => Number.isFinite(v) && v > 0)
        : [];
      if (!valid.length) return fallbackMs;
      valid.sort((a, b) => a - b);
      const idx = Math.min(valid.length - 1, Math.max(0, Math.ceil(valid.length * q) - 1));
      return valid[idx];
    };
    const queueWaitMs = Math.max(0, Number(opts?.queueWaitMs ?? 300));
    const condenseMs = Number.isFinite(Number(opts?.condenseMs)) && Number(opts.condenseMs) > 0
      ? Number(opts.condenseMs)
      : percentile(opts?.condenseHistoryMs, 0.9, 900);
    const resynthMs = Number.isFinite(Number(opts?.resynthMs)) && Number(opts.resynthMs) > 0
      ? Number(opts.resynthMs)
      : percentile(opts?.resynthHistoryMs, 0.9, 1400);
    const decodeMarginMs = Math.max(50, Number(opts?.decodeMarginMs ?? 150));
    const safetyMarginMs = Math.max(100, Number(opts?.safetyMarginMs ?? 250));
    const totalSec = (queueWaitMs + condenseMs + resynthMs + decodeMarginMs + safetyMarginMs) / 1000;
    return Number(Math.max(minFloorSec, totalSec).toFixed(3));
  }

  function evaluateClosedLoopResynthAdoption(origMeta, resynthMeta, opts = {}) {
    const raw1 = Number(origMeta?.rawDurationSec || 0);
    const adj1 = Number(origMeta?.adjustedDurationSec || raw1 || 0);
    const slot = Number(origMeta?.targetDurationSec || resynthMeta?.targetDurationSec || 0);
    const raw2 = Number(resynthMeta?.rawDurationSec || 0);
    const adj2 = Number(resynthMeta?.adjustedDurationSec || raw2 || 0);
    const effectiveCap = Math.max(
      1.2,
      Number(opts?.effectiveCap || origMeta?.requiredRatioCap || origMeta?.effectiveSpeedCap || 1.42)
    );
    const targetSpeedThreshold = Math.max(1.1, Number(opts?.targetSpeedThreshold || 1.35));
    const minGainSec = Math.max(0.05, Number(opts?.minGainSec ?? 0.15));
    const minRatioDrop = Math.max(0.01, Number(opts?.minRatioDrop ?? 0.05));
    const minCrossRawDeltaSec = Math.max(0.01, Number(opts?.minCrossRawDeltaSec ?? 0.04));

    if (!(raw1 > 0 && raw2 > 0)) {
      return { adopt: false, reason: "invalid_duration", rawDeltaSec: 0, ratioDelta: 0 };
    }
    const rawDeltaSec = Number((raw1 - raw2).toFixed(3));
    if (raw2 >= raw1) {
      return { adopt: false, reason: "not_shorter_raw", rawDeltaSec, ratioDelta: 0 };
    }
    const fitsSlotOrNotWorse = adj2 <= adj1 + 0.01 || (slot > 0 && adj2 <= slot * 1.03);
    if (!fitsSlotOrNotWorse) {
      return { adopt: false, reason: "adjusted_duration_worse", rawDeltaSec, ratioDelta: 0 };
    }
    const r1 = Number(origMeta?.requiredSpeed || (slot > 0 ? raw1 / slot : 0));
    const r2 = Number(resynthMeta?.requiredSpeed || (slot > 0 ? raw2 / slot : 0));
    const ratioDelta = Number((r1 - r2).toFixed(3));

    const crossedCap = r1 > effectiveCap && r2 <= effectiveCap && rawDeltaSec >= minCrossRawDeltaSec;
    if (crossedCap) {
      return { adopt: true, reason: "accepted_cap_cross", rawDeltaSec, ratioDelta, r1, r2 };
    }
    const crossedTarget =
      r1 > targetSpeedThreshold && r2 <= targetSpeedThreshold && rawDeltaSec >= minCrossRawDeltaSec;
    if (crossedTarget) {
      return { adopt: true, reason: "accepted_target_cross", rawDeltaSec, ratioDelta, r1, r2 };
    }
    if (rawDeltaSec >= minGainSec && ratioDelta >= minRatioDrop) {
      return { adopt: true, reason: "accepted_gain", rawDeltaSec, ratioDelta, r1, r2 };
    }
    return { adopt: false, reason: "insufficient_gain", rawDeltaSec, ratioDelta, r1, r2 };
  }

  function resolveMinimalDubHudState({
    dubbingEnabled = false,
    ttsPhase = "idle",
    firstDubDelayed = false,
    adaptiveEnabled = false,
    adaptiveState = "NORMAL",
    closedLoopEnabled = false,
    closedLoopActive = false,
  } = {}) {
    if (!dubbingEnabled) {
      return { text: "더빙 끔", detail: "AI 더빙 꺼짐", phase: "idle" };
    }
    const ph = String(ttsPhase || "idle");
    const adState = String(adaptiveState || "NORMAL").toUpperCase();
    if (ph === "error" || Boolean(firstDubDelayed)) {
      return { text: "지연 중", detail: "더빙 준비 지연", phase: "warning" };
    }
    if (adaptiveEnabled && (adState === "CAUTION" || adState === "CRITICAL" || adState === "EMERGENCY")) {
      return { text: "안정화", detail: "재생 안정화 중", phase: "warning" };
    }
    if (closedLoopEnabled && Boolean(closedLoopActive)) {
      return { text: "최적화", detail: "더빙 길이 최적화 중", phase: "active" };
    }
    if (ph === "speaking") {
      return { text: "더빙 중", detail: "AI 더빙 재생 중", phase: "speaking" };
    }
    return { text: "준비 중", detail: "더빙 준비 중", phase: "loading" };
  }

  const EDGE_TTS_CANONICAL = new Map([
    ["ko-kr-sunhineural", "ko-KR-SunHiNeural"],
    ["ko-kr-injoonneural", "ko-KR-InJoonNeural"],
    ["ko-kr-hyunsumultilingualneural", "ko-KR-HyunsuMultilingualNeural"],
  ]);
  const EDGE_TTS_MALE_SET = new Set([
    "ko-kr-injoonneural",
    "ko-kr-hyunsumultilingualneural",
  ]);
  const EDGE_TTS_MALE_ROTATION = ["ko-KR-InJoonNeural", "ko-KR-HyunsuMultilingualNeural"];
  const EDGE_TTS_FEMALE_ROTATION = ["ko-KR-SunHiNeural"];

  const QWEN3_VOICE_IDS = new Set(["sohee", "serena", "vivian", "ryan", "dylan", "aiden"]);
  const QWEN3_MALE_SET = new Set(["ryan", "dylan", "aiden"]);
  const QWEN3_MALE_ROTATION = ["ryan", "dylan", "aiden"];
  const QWEN3_FEMALE_ROTATION = ["sohee", "serena", "vivian"];

  function normalizeEngineId(engine) {
    const clean = String(engine || "supertonic").trim().toLowerCase();
    if (clean === "edge_tts" || clean === "edge") return "edge_tts";
    if (clean === "qwen3" || clean === "qwen3_clone") return clean;
    return "supertonic";
  }

  function genderMarkForVoice(voiceId, speakerGender = "") {
    const clean = String(voiceId || "").trim();
    const low = clean.toLowerCase();
    if (low === "clone") {
      const g = String(speakerGender || "").trim().toLowerCase();
      if (g === "male") return "♂";
      if (g === "female") return "♀";
      return "🎙";
    }
    if (EDGE_TTS_MALE_SET.has(low) || QWEN3_MALE_SET.has(low) || /^M[1-5]$/i.test(clean)) return "♂";
    if (EDGE_TTS_CANONICAL.has(low) || QWEN3_VOICE_IDS.has(low) || /^F[1-5]$/i.test(clean)) return "♀";
    return String(speakerGender || "").trim().toLowerCase() === "male" ? "♂" : "♀";
  }

  function normalizeTtsLang(rawLang) {
    return String(rawLang || "ko").split("-")[0].trim().toLowerCase() || "ko";
  }

  function buildClipKey(
    seg,
    voiceId,
    speed,
    maxDurationSec,
    engine = "supertonic",
    targetLang = "ko",
    ttsTextOverride = null
  ) {
    const txt = ttsTextOverride !== null && ttsTextOverride !== undefined
      ? normalizeSegmentText(ttsTextOverride)
      : normalizeSegmentText(seg?.translated_text || seg?.source_text || "");
    const spd = Number(speed || 1.08).toFixed(2);
    let cap = Number(maxDurationSec || 0).toFixed(2);
    if (maxDurationSec && seg?.dubbingTargetSec) cap += "/" + seg.dubbingTargetSec.toFixed(3);
    const eng = normalizeEngineId(engine);
    const lng = normalizeTtsLang(seg?.target_lang || targetLang || "ko");
    const spk = eng === "qwen3_clone" ? `:${String(seg?.speaker || "S1").trim().toUpperCase() || "S1"}` : "";
    return `${lng}|${eng}|${voiceId || "F2"}${spk}|${spd}|${cap}|${txt}`;
  }

  function canonicalEdgeVoiceId(voiceId) {
    const clean = String(voiceId || "").trim();
    const mapped = EDGE_TTS_CANONICAL.get(clean.toLowerCase());
    if (mapped) return mapped;
    if (/^[a-z]{2,3}-[a-z]{2}-[a-z0-9]+neural$/i.test(clean)) return clean;
    return "";
  }

  function isValidConcreteVoiceId(voiceId, engine = "supertonic") {
    const eng = normalizeEngineId(engine);
    const clean = String(voiceId || "").trim();
    if (!clean) return false;
    if (eng === "edge_tts") return Boolean(canonicalEdgeVoiceId(clean));
    if (eng === "qwen3_clone") return clean.toLowerCase() === "clone";
    if (eng === "qwen3") return QWEN3_VOICE_IDS.has(clean.toLowerCase());
    return /^[FM][1-5]$/.test(clean.toUpperCase());
  }

  function resolveSegmentVoiceId(
    seg,
    configVoiceId = "auto",
    speakerVoiceOverrides = null,
    engine = "supertonic",
    genderVoicePrefs = null
  ) {
    const eng = normalizeEngineId(engine);
    if (eng === "qwen3_clone") {
      return "clone";
    }

    const mode = String(configVoiceId || "auto").trim();
    const modeLow = mode.toLowerCase();
    const spk = String(seg?.speaker || "").trim().toUpperCase();
    const prefFemale = isValidConcreteVoiceId(genderVoicePrefs?.femaleVoiceId, "supertonic")
      ? String(genderVoicePrefs.femaleVoiceId).trim().toUpperCase()
      : "F2";
    const prefMale = isValidConcreteVoiceId(genderVoicePrefs?.maleVoiceId, "supertonic")
      ? String(genderVoicePrefs.maleVoiceId).trim().toUpperCase()
      : "M3";

    if (eng === "edge_tts") {
      if (mode && mode.toLowerCase() !== "auto") {
        const direct = canonicalEdgeVoiceId(mode);
        if (direct) return direct;
      }
      if (speakerVoiceOverrides && spk) {
        const custom = typeof speakerVoiceOverrides.get === "function"
          ? speakerVoiceOverrides.get(spk)
          : speakerVoiceOverrides[spk];
        const resolvedCustom = canonicalEdgeVoiceId(custom);
        if (resolvedCustom) return resolvedCustom;
      }
      const rawSegGender = String(seg?.speaker_gender || "").trim().toLowerCase();
      const rawSegVoice = String(seg?.voice_id || "").trim().toUpperCase();
      const inferredMale = rawSegGender === "male" || /^M[1-5]$/.test(rawSegVoice);
      const inferredFemale = rawSegGender === "female" || /^F[1-5]$/.test(rawSegVoice);
      const spkIdx = spk.startsWith("S") && /^\d+$/.test(spk.slice(1)) ? Math.max(0, Number(spk.slice(1)) - 1) : 0;
      if (inferredMale) return EDGE_TTS_MALE_ROTATION[spkIdx % EDGE_TTS_MALE_ROTATION.length];
      if (inferredFemale) return EDGE_TTS_FEMALE_ROTATION[spkIdx % EDGE_TTS_FEMALE_ROTATION.length];
      const mixed = ["ko-KR-SunHiNeural", "ko-KR-InJoonNeural", "ko-KR-HyunsuMultilingualNeural"];
      return mixed[spkIdx % mixed.length];
    }

    if (eng === "qwen3") {
      if (mode && mode.toLowerCase() !== "auto") {
        if (isValidConcreteVoiceId(mode, "qwen3")) return mode.toLowerCase();
      }
      if (speakerVoiceOverrides && spk) {
        const custom = typeof speakerVoiceOverrides.get === "function"
          ? speakerVoiceOverrides.get(spk)
          : speakerVoiceOverrides[spk];
        if (isValidConcreteVoiceId(custom, "qwen3")) {
          return String(custom).trim().toLowerCase();
        }
      }
      const rawSegGender = String(seg?.speaker_gender || "").trim().toLowerCase();
      const rawSegVoice = String(seg?.voice_id || "").trim().toUpperCase();
      const inferredMale = rawSegGender === "male" || /^M[1-5]$/.test(rawSegVoice);
      const inferredFemale = rawSegGender === "female" || /^F[1-5]$/.test(rawSegVoice);
      const spkIdx = spk.startsWith("S") && /^\d+$/.test(spk.slice(1)) ? Math.max(0, Number(spk.slice(1)) - 1) : 0;
      if (inferredMale) return QWEN3_MALE_ROTATION[spkIdx % QWEN3_MALE_ROTATION.length];
      if (inferredFemale) return QWEN3_FEMALE_ROTATION[spkIdx % QWEN3_FEMALE_ROTATION.length];
      const mixed = ["sohee", "ryan", "serena", "dylan", "vivian", "aiden"];
      return mixed[spkIdx % mixed.length];
    }

    if (modeLow === "female") {
      return prefFemale;
    }
    if (modeLow === "male") {
      return prefMale;
    }

    if (mode && modeLow !== "auto") {
      return isValidConcreteVoiceId(mode, "supertonic") ? mode.toUpperCase() : prefFemale;
    }

    if (speakerVoiceOverrides && spk) {
      const custom = typeof speakerVoiceOverrides.get === "function"
        ? speakerVoiceOverrides.get(spk)
        : speakerVoiceOverrides[spk];
      if (isValidConcreteVoiceId(custom, "supertonic")) {
        return String(custom).trim().toUpperCase();
      }
    }

    const gender = String(seg?.speaker_gender || "").trim().toLowerCase();
    const segVoice = String(seg?.voice_id || "").trim().toUpperCase();
    if (
      gender === "female" &&
      (prefFemale !== "F2" || !isValidConcreteVoiceId(segVoice, "supertonic") || segVoice === "F2" || (segVoice === "F1" && (!spk || spk === "S1")))
    ) {
      return prefFemale;
    }
    if (
      gender === "male" &&
      (prefMale !== "M3" || !isValidConcreteVoiceId(segVoice, "supertonic") || segVoice === "M3")
    ) {
      return prefMale;
    }
    if (isValidConcreteVoiceId(segVoice, "supertonic")) {
      return segVoice;
    }

    if (gender === "male") return prefMale;
    if (gender === "female") return prefFemale;

    if (spk.startsWith("S") && /^\d+$/.test(spk.slice(1))) {
      const spkIdx = Number(spk.slice(1));
      const autoRotation = [prefFemale, prefMale, "F4", "M1", "F3", "M4"];
      return autoRotation[(Math.max(1, spkIdx) - 1) % autoRotation.length];
    }
    return prefFemale;
  }

  function createTtsDubber(options = {}) {
    const getVideo = options.getVideo || (() => null);
    const getPairedAudio = options.getPairedAudio || (() => null);
    const isPairedAudioActive = options.isPairedAudioActive || (() => false);
    const isBgmStemActive = options.isBgmStemActive || (() => false);
    const isRealtimeVocalCancelActive = options.isRealtimeVocalCancelActive || (() => false);
    const readSegments = options.getSegments || (() => []);
    let planned = null;
    let seekSplitBoundary = null;
    function getSegments() {
      const rows = readSegments();
      const revision = options.getSegmentsRevision?.();
      const joinTurns = isochronousMode !== false && lang === "ko";
      const offset = Number(getSubtitleOffsetSec() || 0);
      if (revision !== undefined && planned && planned.rows === rows && planned.revision === revision &&
          planned.speed === speed && planned.length === rows.length && planned.joinTurns === joinTurns &&
          planned.offset === offset && planned.splitKey === (seekSplitBoundary ? `${seekSplitBoundary.timeSec}|${seekSplitBoundary.targetSegIndex ?? ""}` : "")) {
        return planned.timeline;
      }
      let source = rows;
      const splitPin = seekSplitBoundary;
      if (joinTurns) {
        const rowsByIdx = new Map();
        for (const r of rows) {
          if (r && r.index != null) rowsByIdx.set(r.index, r);
        }
        const previousPairs = new Map();
        for (const s of planned?.timeline || []) {
          if (!s || s.dubbingContinuationIndex == null || s.index == null) continue;
          const contList = s.dubbingContinuationIndices || [s.dubbingContinuationIndex];
          if (splitPin) {
            const firstRawStart = Number(s.start_sec || 0) + offset;
            const splitHitsCont = contList.some((cIdx) => {
              if (splitPin.targetSegIndex != null && cIdx === splitPin.targetSegIndex) return true;
              const cRow = rowsByIdx.get(cIdx);
              if (!cRow) return false;
              const cStart = Number(cRow.start_sec || 0) + offset;
              return firstRawStart < splitPin.timeSec - 0.15 && Math.abs(cStart - splitPin.timeSec) <= 0.45;
            });
            if (splitHitsCont) continue;
          }
          previousPairs.set(s.index, contList);
        }
        const video = getVideo();
        const earliest = Number(video?.currentTime || 0) + (video && !video.paused ? 0.7 : -0.03);
        source = joinKoreanDubbingCues(rows, (first, next) => {
          if (first.index == null || next.index == null) return false;
          if (splitPin) {
            if (splitPin.targetSegIndex != null && next.index === splitPin.targetSegIndex) {
              return false;
            }
            const firstRawStart = Number(first.start_sec || 0) + offset;
            const nextRawStart = Number(next.start_sec || 0) + offset;
            if (firstRawStart < splitPin.timeSec - 0.15 &&
                nextRawStart >= splitPin.timeSec - 0.35 &&
                nextRawStart <= splitPin.timeSec + 0.45) {
              return false;
            }
          }
          const prevCont = previousPairs.get(first.index);
          return (Array.isArray(prevCont) && prevCont.includes(next.index)) ||
            getSegmentSyncStart(first, offset, false) >= earliest;
        });
      }
      const baseTimeline = planDubbingTimeline(source, speed);
      let timeline = isochronousMode === true ? applyOverflowSlackBorrowing(baseTimeline, speed) : baseTimeline;
      if (splitPin && Array.isArray(timeline) && timeline.length) {
        let splitIdx = -1;
        if (splitPin.targetSegIndex != null) {
          splitIdx = timeline.findIndex((s) => s && s.index === splitPin.targetSegIndex);
        }
        if (splitIdx < 0) {
          splitIdx = timeline.findIndex((s) => {
            if (!s) return false;
            const rStart = Number(s.start_sec || 0) + offset;
            return Math.abs(rStart - splitPin.timeSec) <= 0.35;
          });
        }
        if (splitIdx > 0 && timeline[splitIdx]?.dubbingStartSec != null) {
          const prevStart = Number(timeline[splitIdx - 1]?.start_sec || 0) + offset;
          const targetRawStart = Number(timeline[splitIdx]?.start_sec || 0) + offset;
          if (prevStart < targetRawStart - 0.15) {
            const copy = { ...timeline[splitIdx] };
            delete copy.dubbingStartSec;
            delete copy.dubbingTargetSec;
            timeline = timeline.slice();
            timeline[splitIdx] = copy;
          }
        }
      }
      planned = {
        rows,
        length: rows.length,
        revision,
        speed,
        joinTurns,
        offset,
        splitKey: splitPin ? `${splitPin.timeSec}|${splitPin.targetSegIndex ?? ""}` : "",
        timeline,
      };
      return timeline;
    }
    const getSubtitleOffsetSec = options.getSubtitleOffsetSec || (() => 0);
    const getPlaybackFloor = options.getPlaybackFloor || (() => null);
    const isPlaybackStaged = options.isPlaybackStaged || (() => false);
    const onCueAudioStart = options.onCueAudioStart || (() => {});
    const onCueAudioEnd = options.onCueAudioEnd || (() => {});
    const getSessionId = options.getSessionId || (() => "");
    const getGenerationId = options.getGenerationId || (() => null);
    const onStatus = options.onStatus || (() => {});
    const onError = options.onError || (() => {});
    const onSpeakingChange = options.onSpeakingChange || (() => {});

    const bufferCache = new Map(); // clipKey -> AudioBuffer | null(무음)
    const clipMetaCache = new Map(); // clipKey -> { rawDurationSec, adjustedDurationSec, ... }
    const inflight = new Map(); // clipKey -> AbortController
    const failedClips = new Map(); // clipKey -> retryAllowedAtMs
    const triggeredKeys = new Set();
    function markSegmentTriggered(seg, segKey) {
      if (segKey) {
        triggeredKeys.add(segKey);
      }
      const contList = Array.isArray(seg?.dubbingContinuationIndices)
        ? seg.dubbingContinuationIndices
        : seg?.dubbingContinuationIndex != null
          ? [seg.dubbingContinuationIndex]
          : [];
      for (const cIdx of contList) {
        if (cIdx !== undefined && cIdx !== null) {
          triggeredKeys.add(String(cIdx));
        }
      }
      while (triggeredKeys.size > 400) {
        triggeredKeys.delete(triggeredKeys.values().next().value);
      }
    }
    const elementSources = new WeakMap();
    const speakerVoiceOverrides = new Map();
    const dubTextOverrides = new Map(); // condenseKey -> condensed dub text (자막 원문과 분리)
    const condensedAttempted = new Set(); // condenseKey (큐 리비전당 최대 1회)
    const condensedSegKeys = new Set(); // 프리페치 채택 완료된 condensed segKey
    const playedCondensedSegKeys = new Set(); // 실제 WebAudio 재생까지 진입한 condensed segKey
    const condenseLatencyHistory = [];
    const resynthLatencyHistory = [];
    const condenseStats = {
      attempts: 0,
      accepted: 0,
      playedCondensedCount: 0,
      rejected: 0,
      rejectedQuality: 0,
      failed: 0,
      cancelled: 0,
      skippedDeadline: 0,
      skippedEngine: 0,
      skippedPrePlayback: 0,
      preflightAttempts: 0,
      preflightAccepted: 0,
      acceptedCapCross: 0,
      acceptedTargetCross: 0,
      acceptedGain: 0,
      rejectedSmallGain: 0,
      rejectedNotShorter: 0,
      rejectedAdjustedWorse: 0,
    };
    let synthCount = 0;
    let lastSynthMs = null;
    let lastClipMeta = null;
    let ttsRateBaselineReady = null;
    let ttsRateBaselineMs = null;
    let ttsProductionRateEwma = null;

    let warmupCooldownUntil = 0;
    let synthCooldownUntil = 0;
    let lastErrorMessage = "";
    let lastErrorToastAt = 0;

    let enabled = Boolean(options.enabled);
    let voiceId = String(options.voiceId || "auto");
    let femaleVoiceId = isValidConcreteVoiceId(options.femaleVoiceId, "supertonic")
      ? String(options.femaleVoiceId).trim().toUpperCase()
      : "F2";
    let maleVoiceId = isValidConcreteVoiceId(options.maleVoiceId, "supertonic")
      ? String(options.maleVoiceId).trim().toUpperCase()
      : "M3";
    const resolveScopedVoice = (seg) =>
      resolveSegmentVoiceId(seg, voiceId, speakerVoiceOverrides, engine, { femaleVoiceId, maleVoiceId });
    let testSampleTurn = 0;
    let speed = Number(options.speed || 1.08);
    let duckLevel = Math.max(0, Math.min(1, Number(options.duckLevel ?? 0.15)));
    let ttsVolume = Math.max(0, Math.min(2.0, Number(options.ttsVolume ?? 1.0)));
    let engine = normalizeEngineId(options.engine || "supertonic");
    let lang = normalizeTtsLang(options.lang || "ko");
    let closedLoopRecompress = Boolean(options.closedLoopRecompress);
    let isochronousMode =
      options.isochronousMode !== undefined && options.isochronousMode !== null
        ? Boolean(options.isochronousMode)
        : null;
    let condenseInflightCount = 0;
    const closedLoopMinRequiredSpeed = Math.max(1.1, Number(options.closedLoopMinRequiredSpeed || 1.35));
    const closedLoopMinDeadlineSec = Math.max(0.2, Number(options.closedLoopMinDeadlineSec ?? 1.2));

    function buildCondenseKey(seg, idx, baseText) {
      const uid = seg?.index !== undefined && seg?.index !== null ? seg.index : idx;
      return `${uid}|${normalizeSegmentText(baseText)}`;
    }

    function resolveEffectiveTtsText(segments, index, offsetSec = 0) {
      const baseText = resolveSegmentTtsText(segments, index, offsetSec);
      if (!baseText) return "";
      const seg = segments[index];
      const explicitDub = normalizeSegmentText(seg?.dub_text || "");
      if (explicitDub) return explicitDub;
      const override = dubTextOverrides.get(buildCondenseKey(seg, index, baseText));
      return override || baseText;
    }

    let audioCtx = null;
    let videoGain = null;
    let pairedGain = null;
    let videoDryGain = null;
    let videoWetGain = null;
    let pairedDryGain = null;
    let pairedWetGain = null;
    const stemOutputs = new WeakMap();
    let ttsGain = null;
    let testSampleGain = null;
    let ttsOutputNode = null;
    let activeSource = null;
    let testSampleSource = null;
    let activeSegKey = "";
    let activeMeta = null; // { idx, segKey, startedPerfMs, bufferDurationSec, startOffsetSec, playbackRate, segVoice }
    let pausedResume = null;
    let lastNotifiedSpeakingIdx = -1;
    const pendingQueue = []; // 겹침 시 현재 문장을 자르지 않고 자연 이어 말하기 대기열
    let ducked = false;
    let lastObservedTime = -1;
    let recentSeekPin = null;
    let maxBufferEntries = 96;
    let maxConcurrentFetch = 3;
    let warmedUp = false;
    let warmupPromise = null;
    let statusMessage = "대기";

    function isGpuEngine() {
      return engine === "qwen3" || engine === "qwen3_clone";
    }

    function getEffectiveMaxConcurrent() {
      if (options.maxConcurrentFetch !== undefined) {
        return Math.max(1, Number(options.maxConcurrentFetch) || 1);
      }
      return isGpuEngine() ? 1 : maxConcurrentFetch;
    }

    function emitStatus(text, phase = "idle", detail = "") {
      statusMessage = text;
      try {
        onStatus({
          text,
          phase,
          detail,
          enabled,
          ducked,
          inflightCount: inflight.size,
          cachedCount: bufferCache.size,
        });
      } catch {
        // UI 상태 콜백 오류가 Web Audio 더빙 스케줄링을 중단시키지 않도록 보호
      }
    }

    function notifyError(message) {
      const msg = String(message || "TTS 처리 오류").trim();
      lastErrorMessage = msg;
      const now = Date.now();
      if (now - lastErrorToastAt > 6000) {
        lastErrorToastAt = now;
        try {
          onError(msg);
        } catch {
          // 무시
        }
      }
      return msg;
    }

    async function extractResponseError(res, fallbackPrefix = "TTS 오류") {
      try {
        if (typeof res?.json === "function") {
          const data = await res.json();
          if (data && data.detail) return String(data.detail);
        }
      } catch {
        // 무시
      }
      return `${fallbackPrefix} (${res?.status || "network"})`;
    }

    function connectSourceWithVocalCancel(srcNode, masterGain) {
      if (
        !audioCtx ||
        typeof audioCtx.createBiquadFilter !== "function" ||
        typeof audioCtx.createChannelSplitter !== "function" ||
        typeof audioCtx.createChannelMerger !== "function"
      ) {
        srcNode.connect(masterGain);
        return { dryGain: null, wetGain: null };
      }

      const dryGain = audioCtx.createGain();
      dryGain.gain.value = 1;
      srcNode.connect(dryGain);
      dryGain.connect(masterGain);

      // 0ms 실시간 3밴드 크로스오버 Mid-Side 보컬 제거 버스:
      // <135Hz(서브베이스/킥) 및 >6.2kHz(하이햇/공기감) 유지 + 135~6200Hz(남녀 보컬 핵심 대역) 중앙 음성(Mid) 강력 감쇠
      const wetGain = audioCtx.createGain();
      wetGain.gain.value = 0;
      wetGain.connect(masterGain);

      const lowLP = audioCtx.createBiquadFilter();
      lowLP.type = "lowpass";
      lowLP.frequency.value = 135;
      lowLP.Q.value = 0.707;
      srcNode.connect(lowLP);
      lowLP.connect(wetGain);

      const highHP = audioCtx.createBiquadFilter();
      highHP.type = "highpass";
      highHP.frequency.value = 6200;
      highHP.Q.value = 0.707;
      const highTrim = audioCtx.createGain();
      highTrim.gain.value = 0.72;
      srcNode.connect(highHP);
      highHP.connect(highTrim);
      highTrim.connect(wetGain);

      const midHP = audioCtx.createBiquadFilter();
      midHP.type = "highpass";
      midHP.frequency.value = 135;
      midHP.Q.value = 0.707;
      const midLP = audioCtx.createBiquadFilter();
      midLP.type = "lowpass";
      midLP.frequency.value = 6200;
      midLP.Q.value = 0.707;
      const splitter = audioCtx.createChannelSplitter(2);
      const merger = audioCtx.createChannelMerger(2);

      // alpha=0.08 (중앙 보컬 ~-22dB 감쇠), beta=1.18 (스테레오 BGM 보존)
      const l2l = audioCtx.createGain();
      const r2l = audioCtx.createGain();
      const l2r = audioCtx.createGain();
      const r2r = audioCtx.createGain();
      l2l.gain.value = 0.63;
      r2l.gain.value = -0.55;
      l2r.gain.value = -0.55;
      r2r.gain.value = 0.63;

      srcNode.connect(midHP);
      midHP.connect(midLP);
      midLP.connect(splitter);
      splitter.connect(l2l, 0);
      splitter.connect(r2l, 1);
      splitter.connect(l2r, 0);
      splitter.connect(r2r, 1);
      l2l.connect(merger, 0, 0);
      r2l.connect(merger, 0, 0);
      l2r.connect(merger, 0, 1);
      r2r.connect(merger, 0, 1);
      merger.connect(wetGain);

      return { dryGain, wetGain };
    }

    function bindAudioUnlockListeners() {
      if (!audioCtx || audioCtx.__snapUnlockBound) return;
      audioCtx.__snapUnlockBound = true;
      const syncOnResume = () => {
        if (!audioCtx || audioCtx.state !== "running") return;
        applyGainTargets(true);
      };
      if (typeof audioCtx.addEventListener === "function") {
        audioCtx.addEventListener("statechange", syncOnResume);
      }
      if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
        const tryUnlock = () => {
          if (!audioCtx) return;
          if (audioCtx.state === "suspended" && typeof audioCtx.resume === "function") {
            void Promise.resolve(audioCtx.resume()).then(syncOnResume).catch(() => {});
          } else {
            syncOnResume();
          }
        };
        document.addEventListener("pointerdown", tryUnlock, { capture: true, passive: true });
        document.addEventListener("keydown", tryUnlock, { capture: true, passive: true });
      }
    }

    function ensureAudioGraph(allowCreate = false) {
      const AudioCtx = root.AudioContext || root.webkitAudioContext;
      if (!AudioCtx) return null;
      if (!audioCtx) {
        if (!allowCreate) return null;
        try {
          audioCtx = new AudioCtx();
          bindAudioUnlockListeners();
          ttsGain = audioCtx.createGain();
          ttsGain.gain.value = ttsVolume;
          // 100% 초과 부스트 구간에서도 파형이 찢어지지 않도록 소프트 리미터 연결
          if (typeof audioCtx.createDynamicsCompressor === "function") {
            const limiter = audioCtx.createDynamicsCompressor();
            limiter.threshold.value = -5;
            limiter.knee.value = 8;
            limiter.ratio.value = 6;
            limiter.attack.value = 0.003;
            limiter.release.value = 0.08;
            ttsOutputNode = limiter;
            ttsGain.connect(limiter);
            limiter.connect(audioCtx.destination);
          } else {
            ttsOutputNode = audioCtx.destination;
            ttsGain.connect(audioCtx.destination);
          }
        } catch {
          audioCtx = null;
          return null;
        }
      }

      if (audioCtx.state === "suspended") {
        if (typeof audioCtx.resume === "function") {
          void Promise.resolve(audioCtx.resume()).catch(() => {});
        }
        // Chromium에서 suspended 상태 AudioContext에 createMediaElementSource를 연결하면 원음 <video>/<audio>가 완전 무음되므로 running 전환 전까지 연결 지연
        if (audioCtx.state === "suspended") {
          return audioCtx;
        }
      }

      const video = getVideo();
      if (video && !elementSources.has(video)) {
        try {
          const vSrc = audioCtx.createMediaElementSource(video);
          videoGain = audioCtx.createGain();
          videoGain.gain.value = 1;
          const vBus = connectSourceWithVocalCancel(vSrc, videoGain);
          videoDryGain = vBus.dryGain;
          videoWetGain = vBus.wetGain;
          videoGain.connect(audioCtx.destination);
          elementSources.set(video, { source: vSrc, gain: videoGain });
        } catch {
          // 동일 엘리먼트 중복 연결·정책 오류 방지
        }
      }

      const paired = getPairedAudio();
      if (paired && isPairedAudioActive() && !elementSources.has(paired)) {
        try {
          const pSrc = audioCtx.createMediaElementSource(paired);
          pairedGain = audioCtx.createGain();
          pairedGain.gain.value = 1;
          const pBus = connectSourceWithVocalCancel(pSrc, pairedGain);
          pairedDryGain = pBus.dryGain;
          pairedWetGain = pBus.wetGain;
          pairedGain.connect(audioCtx.destination);
          elementSources.set(paired, { source: pSrc, gain: pairedGain });
        } catch {
          // 무시
        }
      }

      return audioCtx;
    }

    function applyGainTargets(immediate = false) {
      const pairedActive = Boolean(isPairedAudioActive());
      const bgmActive = Boolean(isBgmStemActive());
      const realtimeCancel = Boolean(!bgmActive && isRealtimeVocalCancelActive());
      const ctx = ensureAudioGraph(pairedActive || enabled || bgmActive || realtimeCancel);
      if (!ctx) return;

      const video = getVideo();
      const videoPaused = Boolean(video && (video.paused || video.ended));
      const isMuted = Boolean(video?.muted);
      const masterVol = Number.isFinite(Number(video?.volume)) ? Number(video.volume) : 1;
      // 실시간 보컬 제거 중에는 이미 원음 보컬을 억제하므로 더빙 중 원음 감쇠(덕킹)를 이중 적용하지 않는다
      const shouldDuck = Boolean(enabled && ducked && !realtimeCancel);
      const duckScale = shouldDuck ? Math.max(0, Math.min(1, duckLevel)) : 1;
      const now = ctx.currentTime;
      const tau = immediate ? 0.005 : bgmActive ? 0.038 : shouldDuck ? 0.045 : 0.14;
      const filterTau = immediate ? 0.005 : 0.015;
      const dryTarget = realtimeCancel ? 0 : 1;
      const wetTarget = realtimeCancel ? 1 : 0;

      if (videoDryGain && videoWetGain) {
        if (immediate) {
          videoDryGain.gain.setValueAtTime(dryTarget, now);
          videoWetGain.gain.setValueAtTime(wetTarget, now);
        } else {
          videoDryGain.gain.setTargetAtTime(dryTarget, now, filterTau);
          videoWetGain.gain.setTargetAtTime(wetTarget, now, filterTau);
        }
      }
      if (pairedDryGain && pairedWetGain) {
        if (immediate) {
          pairedDryGain.gain.setValueAtTime(dryTarget, now);
          pairedWetGain.gain.setValueAtTime(wetTarget, now);
        } else {
          pairedDryGain.gain.setTargetAtTime(dryTarget, now, filterTau);
          pairedWetGain.gain.setTargetAtTime(wetTarget, now, filterTau);
        }
      }

      if (videoGain) {
        // 일시정지/종료 상태에서는 원음·실시간 보컬 제거 잔류음이 절대 새어 나오지 않도록 gain을 0으로 즉시 고정한다
        const targetV = (videoPaused || pairedActive || bgmActive) ? 0 : duckScale;
        if (typeof videoGain.gain.cancelScheduledValues === "function") {
          videoGain.gain.cancelScheduledValues(now);
        }
        if (immediate || videoPaused) {
          videoGain.gain.setValueAtTime(targetV, now);
        } else {
          videoGain.gain.setTargetAtTime(targetV, now, tau);
        }
      }
      if (pairedGain) {
        const targetP = (!videoPaused && pairedActive && !bgmActive) ? duckScale : 0;
        if (typeof pairedGain.gain.cancelScheduledValues === "function") {
          pairedGain.gain.cancelScheduledValues(now);
        }
        if (immediate || videoPaused) {
          pairedGain.gain.setValueAtTime(targetP, now);
        } else {
          pairedGain.gain.setTargetAtTime(targetP, now, tau);
        }
      }
      if (ttsGain) {
        const targetT = isMuted ? 0 : Math.max(0, Math.min(2.0, ttsVolume * masterVol));
        ttsGain.gain.setTargetAtTime(targetT, now, 0.02);
      }
      if (testSampleGain) {
        testSampleGain.gain.setTargetAtTime(Math.max(0.2, Math.min(2.0, ttsVolume)), now, 0.02);
      }
    }

    function setStemOutput(element, audible, immediate = false) {
      let output = stemOutputs.get(element);
      if (!output) {
        if (!audible) return false;
        const ctx = ensureAudioGraph(true);
        if (ctx?.state === "suspended") {
          void ctx.resume().catch(() => {});
        }
        if (!ctx || ctx.state === "suspended") return false;
        try {
          const gain = ctx.createGain();
          gain.gain.value = 0;
          ctx.createMediaElementSource(element).connect(gain);
          gain.connect(ctx.destination);
          output = { gain, audible: false };
          stemOutputs.set(element, output);
        } catch {
          return false;
        }
      }
      if (output.audible !== audible || immediate) {
        output.audible = audible;
        if (immediate) {
          output.gain.gain.cancelScheduledValues(audioCtx.currentTime);
          output.gain.gain.setValueAtTime(audible ? 1 : 0, audioCtx.currentTime);
        } else {
          output.gain.gain.setTargetAtTime(audible ? 1 : 0, audioCtx.currentTime, 0.038);
        }
      }
      return true;
    }

    function setDucked(flag) {
      if (ducked === Boolean(flag)) return;
      ducked = Boolean(flag);
      applyGainTargets(false);
    }

    function clearPendingQueue() {
      pendingQueue.length = 0;
    }

    function advanceActiveBufferCursor() {
      if (!activeMeta) return 0;
      const audioNow = Number(audioCtx?.currentTime || 0);
      const dtSec = Math.max(0, audioNow - activeMeta.lastAudioSec);
      const rate = Math.max(0.5, Number(activeMeta.playbackRate || 1));
      activeMeta.bufferPosSec = Number(activeMeta.bufferPosSec || 0) + dtSec * rate;
      activeMeta.lastAudioSec = Math.max(activeMeta.lastAudioSec, audioNow);
      return activeMeta.bufferPosSec;
    }

    function setActivePlaybackRate(src, nextRate) {
      if (!src || !activeMeta) return;
      const clamped = Math.max(0.5, Math.min(2.0, Number(nextRate || 1)));
      if (Math.abs(Number(activeMeta.playbackRate || 1) - clamped) <= 0.02) return;
      advanceActiveBufferCursor();
      src.playbackRate.value = clamped;
      activeMeta.playbackRate = clamped;
    }

    function getActiveRemainingSec() {
      if (!activeSource || !activeMeta) return 0;
      const playedPos = advanceActiveBufferCursor();
      return Math.max(0, Number(activeMeta.bufferDurationSec || 0) - playedPos);
    }

    function getSpeakingSegmentIndex() {
      if (!enabled || !activeSource || !activeMeta) return -1;
      const segs = readSegments();
      if (activeMeta.segIndex !== null && activeMeta.segIndex !== undefined && Array.isArray(segs)) {
        const anchor = isochronousMode === true ? getSegments().find((s) => s.index === activeMeta.segIndex) : null;
        const continuation = anchor?.dubbingContinuationIndex;
        const curPos = segs.findIndex((s) => s && s.index === activeMeta.segIndex);
        const next = segs[curPos + 1];
        if (curPos >= 0 && continuation != null && next?.index === continuation &&
            Number(getVideo()?.currentTime || 0) >= getSegmentSyncStart(next, getSubtitleOffsetSec(), false)) {
          return curPos + 1;
        }
        if (curPos >= 0) return curPos;
      }
      return activeMeta.idx >= 0 ? activeMeta.idx : -1;
    }

    function getSpeakingSegment() {
      if (!enabled || !activeSource || !activeMeta || activeMeta.idx < 0) return null;
      const idx = getSpeakingSegmentIndex();
      return {
        idx,
        segIndex: readSegments()[idx]?.index ?? activeMeta.segIndex ?? null,
        startSec: Number(activeMeta.sStart || 0),
        endSec: Number(activeMeta.sEnd || 0),
      };
    }

    function notifySpeakingSegment() {
      const idxNow = getSpeakingSegmentIndex();
      if (idxNow !== lastNotifiedSpeakingIdx) {
        lastNotifiedSpeakingIdx = idxNow;
        try {
          onSpeakingChange(idxNow);
        } catch {
          // UI 자막 동기화 콜백 예외가 오디오 노드 start/onended 바인딩을 막지 않도록 보호
        }
      }
    }

    function computeCatchupRate(baseRate, lagSec, remainingSlotSec = 0, clipDurationSec = 0) {
      const base = Math.max(0.5, Math.min(2.0, Number(baseRate || 1)));
      // WebAudio AudioBufferSourceNode.playbackRate는 음정(피치)이 함께 변하므로 1.035x(+0.59반음) 이내로 제한하고 시간 압축은 백엔드 WSOLA/휴지압축에 위임
      const maxPitchSafeRate = Math.min(2.0, base * MAX_PITCH_SAFE_MULTIPLIER);
      let desired = base;
      if (lagSec > 0.08) {
        const boost = Math.min(MAX_PITCH_SAFE_MULTIPLIER - 1.0, lagSec * 0.08);
        desired = Math.max(desired, Math.min(maxPitchSafeRate, base + boost));
      }
      if (remainingSlotSec > 0.28 && clipDurationSec > 0.25) {
        const fitRate = clipDurationSec / Math.max(0.28, remainingSlotSec - 0.04);
        if (fitRate > desired) {
          desired = Math.min(maxPitchSafeRate, fitRate);
        }
      }
      return desired;
    }

    function snapshotPausedResume(videoTimeSec) {
      if (!activeSource || !activeMeta || !activeSource.buffer) return;
      const notYetStarted = Number(audioCtx?.currentTime || 0) < activeMeta.audioStartSec;
      const playedPos = notYetStarted
        ? Number(activeMeta.startOffsetSec || 0)
        : advanceActiveBufferCursor();
      const bufDur = Number(activeMeta.bufferDurationSec || activeSource.buffer.duration || 0);
      const remainingAudio = Math.max(0, bufDur - playedPos);
      if (remainingAudio <= 0.02) return;
      const resumeOffset = notYetStarted
        ? Math.max(0, playedPos)
        : Math.max(0, playedPos - 0.10);
      pausedResume = {
        segKey: activeSegKey,
        buffer: activeSource.buffer,
        offsetSec: Math.min(Math.max(0, bufDur - 0.08), resumeOffset),
        voiceLabel: String(activeMeta.segVoice || ""),
        idx: Number(activeMeta.idx ?? -1),
        segIndex: activeMeta.segIndex ?? null,
        sStart: Number(activeMeta.sStart || 0),
        sEnd: Number(activeMeta.sEnd || 0),
        sSlotEnd: Number(activeMeta.sSlotEnd || activeMeta.sEnd || 0),
        videoTime: Number(videoTimeSec || 0),
      };
    }

    function stopActivePlayback(clearQueue = false, shouldNotify = true) {
      if (clearQueue) {
        clearPendingQueue();
      }
      if (activeSource) {
        try {
          activeSource.onended = null;
          activeSource.stop();
        } catch {
          // 이미 정지됨
        }
        activeSource = null;
      }
      activeSegKey = "";
      activeMeta = null;
      setDucked(false);
      if (shouldNotify) {
        notifySpeakingSegment();
      }
    }

    function stopTestSamplePlayback() {
      if (testSampleSource) {
        try {
          testSampleSource.onended = null;
          testSampleSource.stop();
        } catch {
          // 이미 정지됨
        }
        testSampleSource = null;
      }
    }

    function putBufferCache(key, value, meta = null) {
      if (bufferCache.has(key)) {
        bufferCache.delete(key);
      }
      bufferCache.set(key, value);
      if (meta) {
        clipMetaCache.delete(key);
        clipMetaCache.set(key, meta);
      }
      while (bufferCache.size > maxBufferEntries) {
        const oldestKey = bufferCache.keys().next().value;
        bufferCache.delete(oldestKey);
        clipMetaCache.delete(oldestKey);
      }
    }

    function resetTelemetryRate() {
      ttsRateBaselineReady = null;
      ttsRateBaselineMs = null;
      ttsProductionRateEwma = null;
    }

    function observeTtsRate(readyUntil, isWorking) {
      const nowMs = Date.now();
      if (ttsRateBaselineReady === null || ttsRateBaselineMs === null || readyUntil + 0.5 < ttsRateBaselineReady) {
        ttsRateBaselineReady = readyUntil;
        ttsRateBaselineMs = nowMs;
        return;
      }
      const dtSec = (nowMs - ttsRateBaselineMs) / 1000;
      if (dtSec < 0.25) return;
      const deltaMedia = Math.max(0, readyUntil - ttsRateBaselineReady);
      if (isWorking || deltaMedia > 0.05) {
        const inst = Math.min(20, deltaMedia / dtSec);
        ttsProductionRateEwma =
          ttsProductionRateEwma === null ? inst : 0.35 * inst + 0.65 * ttsProductionRateEwma;
      }
      ttsRateBaselineReady = readyUntil;
      ttsRateBaselineMs = nowMs;
    }

    function getTelemetry() {
      const video = getVideo();
      const curTime = Math.max(0, Number(video?.currentTime || 0));
      const segments = getSegments();
      const offsetSec = Number(getSubtitleOffsetSec() || 0);
      const readyUntil = enabled
        ? computeTtsContiguousReadyUntil(
            segments,
            (seg, idx, text) => {
              const cap = computeSlotMaxDuration(segments, idx, offsetSec);
              const segVoice = resolveScopedVoice(seg);
              const segLang = normalizeTtsLang(seg?.target_lang || lang);
              const clipKey = buildClipKey(seg, segVoice, speed, cap, engine, segLang, text);
              if (bufferCache.has(clipKey)) return true;
              const effText = resolveEffectiveTtsText(segments, idx, offsetSec);
              if (effText && effText !== text) {
                const effClipKey = buildClipKey(seg, segVoice, speed, cap, engine, segLang, effText);
                if (bufferCache.has(effClipKey)) return true;
              }
              return false;
            },
            curTime,
            offsetSec
          )
        : curTime;
      if (enabled) {
        observeTtsRate(readyUntil, inflight.size > 0);
      }
      return {
        enabled,
        contiguousReadyUntilSec: readyUntil,
        bufferSec: Number(Math.max(0, readyUntil - curTime).toFixed(3)),
        productionRate: ttsProductionRateEwma === null ? null : Number(ttsProductionRateEwma.toFixed(3)),
        inflightCount: inflight.size,
        cachedCount: bufferCache.size,
        synthCount,
        lastSynthMs,
        lastClipMeta,
        closedLoopRecompress,
        isochronousMode: Boolean(isochronousMode),
        closedLoopInflightCount: condenseInflightCount,
        requiredDeadlineSlackSec: getCurrentRequiredDeadlineSlackSec(),
        engineSpeedProfile: resolveEngineClosedLoopProfile(engine, {
          baseSpeed: speed,
          isochronousMode: Boolean(isochronousMode),
        }),
        condenseStats: { ...condenseStats },
      };
    }

    function abortAllInflight() {
      for (const ctrl of inflight.values()) {
        try {
          ctrl.abort();
        } catch {
          // 무시
        }
      }
      inflight.clear();
    }

    function isRecentSeekTarget(seg, offsetSec, segStart, segEnd) {
      if (!recentSeekPin || Date.now() - recentSeekPin.atMs > 4500) return false;
      const pin = recentSeekPin.timeSec;
      const rawStart = Number(seg?.start_sec ?? segStart) + offsetSec;
      return segEnd >= pin - 0.35 && Math.min(segStart, rawStart) <= pin + 1.5;
    }

    function collectWantedPrefetchKeys(anchorTimeSec) {
      const segments = getSegments();
      const offsetSec = Number(getSubtitleOffsetSec() || 0);
      const wantedKeys = new Set();
      if (!segments.length) return wantedKeys;
      const indices = selectPrefetchIndices(segments, anchorTimeSec, 30, offsetSec, 8);
      for (const idx of indices) {
        const seg = segments[idx];
        const segVoice = resolveScopedVoice(seg);
        const segLang = normalizeTtsLang(seg?.target_lang || lang);
        const cap = computeSlotMaxDuration(segments, idx, offsetSec);
        const baseText = resolveSegmentTtsText(segments, idx, offsetSec);
        const effText = resolveEffectiveTtsText(segments, idx, offsetSec);
        if (effText) wantedKeys.add(buildClipKey(seg, segVoice, speed, cap, engine, segLang, effText));
        if (baseText && baseText !== effText) {
          wantedKeys.add(buildClipKey(seg, segVoice, speed, cap, engine, segLang, baseText));
        }
      }
      return wantedKeys;
    }

    function abortStaleInflightForTime(anchorTimeSec) {
      const wantedKeys = collectWantedPrefetchKeys(anchorTimeSec);
      for (const [k, ctrl] of Array.from(inflight.entries())) {
        if (!wantedKeys.has(k)) {
          try {
            ctrl.abort();
          } catch {
            // 무시
          }
          inflight.delete(k);
        }
      }
    }

    function ensureWarmup() {
      if (warmedUp) return Promise.resolve(true);
      if (warmupPromise) return warmupPromise;
      if (Date.now() < warmupCooldownUntil) return Promise.resolve(false);
      const isGpu = engine === "qwen3" || engine === "qwen3_clone";
      const prepLabel = isGpu
        ? "GPU 모델 로딩 중..."
        : engine === "edge_tts"
          ? "클라우드 성우 연결 준비 중..."
          : "AI 성우 모델 준비 중...";
      emitStatus(prepLabel, "loading");
      const targetEngine = engine;
      warmupPromise = root
        .fetch(`/api/tts/warmup?engine=${encodeURIComponent(targetEngine)}`, { method: "POST" })
        .then(async (res) => {
          if (targetEngine !== engine) return false;
          if (res.ok) {
            warmedUp = true;
            warmupCooldownUntil = 0;
            lastErrorMessage = "";
            return true;
          }
          const errMsg = await extractResponseError(res, "TTS 모델 로드 실패");
          warmupCooldownUntil = Date.now() + 8000;
          notifyError(errMsg);
          if (enabled) emitStatus("더빙 준비 실패", "error", errMsg);
          return false;
        })
        .catch((err) => {
          if (targetEngine !== engine) return false;
          const errMsg = err?.message || "TTS 모델 연결 실패";
          warmupCooldownUntil = Date.now() + 8000;
          notifyError(errMsg);
          if (enabled) emitStatus("더빙 준비 실패", "error", errMsg);
          return false;
        })
        .finally(() => {
          warmupPromise = null;
          if (!enabled || targetEngine !== engine) return;
          if (warmedUp) {
            emitStatus("더빙 준비 완료", "ready");
            tick();
          }
        });
      return warmupPromise;
    }

    async function synthesizeAndDecodeSingle({
      text,
      resolvedVoiceId,
      maxDurationSec,
      targetDurationSec,
      reqLang,
      seg,
      rawStart,
      rawEnd,
      sid,
      signal,
    }) {
      const res = await root.fetch("/api/tts/synthesize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal,
        body: JSON.stringify({
          text,
          engine,
          voice_id: resolvedVoiceId,
          lang: reqLang,
          speed,
          max_duration_sec: maxDurationSec > 0 ? maxDurationSec : null,
          target_duration_sec: targetDurationSec,
          isochronous_mode: isochronousMode,
          session_id: sid || null,
          speaker: seg?.speaker ? String(seg.speaker) : null,
          speaker_gender: seg?.speaker_gender ? String(seg.speaker_gender) : null,
          segment_start_sec: Number.isFinite(rawStart) && rawStart >= 0 ? rawStart : null,
          segment_end_sec: Number.isFinite(rawEnd) && rawEnd >= 0 ? rawEnd : null,
        }),
      });
      if (res.status === 204) {
        return { status: 204, decoded: null, clipMeta: null };
      }
      if (!res.ok) {
        return { status: res.status, errorRes: res, decoded: null, clipMeta: null };
      }
      const arrBuf = await res.arrayBuffer();
      const ctx = ensureAudioGraph(true);
      if (!ctx) return { status: 200, decoded: null, clipMeta: null };
      const decoded = await ctx.decodeAudioData(arrBuf);
      const rawDurHeader = Number(res.headers?.get?.("X-Substream-TTS-Raw-Duration"));
      const adjDurHeader = Number(res.headers?.get?.("X-Substream-TTS-Duration"));
      const spdHeader = Number(res.headers?.get?.("X-Substream-TTS-Speed"));
      const synthMsHeader = Number(res.headers?.get?.("X-Substream-TTS-Synth-Ms"));
      const isoHeader = res.headers?.get?.("X-Substream-TTS-Isochronous");
      const effCapHeader = Number(res.headers?.get?.("X-Substream-TTS-Effective-Cap"));
      const rawDurationSec =
        Number.isFinite(rawDurHeader) && rawDurHeader > 0 ? rawDurHeader : Number(decoded.duration || 0);
      const adjustedDurationSec =
        Number.isFinite(adjDurHeader) && adjDurHeader > 0 ? adjDurHeader : Number(decoded.duration || 0);
      const isochronous = isoHeader === "1" || isoHeader === "true";
      const engProfile = resolveEngineClosedLoopProfile(engine, {
        baseSpeed: speed,
        isochronousMode: isochronous,
        effectiveSpeedCap: Number.isFinite(effCapHeader) && effCapHeader > 0.8 ? effCapHeader : null,
      });
      const slotBudgetSec = targetDurationSec || (maxDurationSec > 0 ? maxDurationSec : null);
      const clipMeta = {
        rawDurationSec: Number(rawDurationSec.toFixed(3)),
        adjustedDurationSec: Number(adjustedDurationSec.toFixed(3)),
        targetDurationSec: slotBudgetSec,
        requiredSpeed:
          rawDurationSec > 0 && slotBudgetSec > 0
            ? Number((rawDurationSec / slotBudgetSec).toFixed(3))
            : null,
        appliedSpeed: Number.isFinite(spdHeader) && spdHeader > 0 ? spdHeader : speed,
        baseSpeed: speed,
        isochronous,
        effectiveSpeedCap: engProfile.effectiveSpeedCap,
        requiredRatioCap: engProfile.requiredRatioCap,
        synthMs: Number.isFinite(synthMsHeader) && synthMsHeader >= 0 ? synthMsHeader : 0,
        cached: res.headers?.get?.("X-Substream-TTS-Cache") === "hit",
      };
      return { status: 200, decoded, clipMeta };
    }

    function pushLatencySample(historyArr, valueMs) {
      const n = Number(valueMs);
      if (!Number.isFinite(n) || n <= 0) return;
      historyArr.push(n);
      if (historyArr.length > 16) historyArr.shift();
    }

    function getCurrentRequiredDeadlineSlackSec() {
      const queueWaitMs =
        inflight.size > 0
          ? Math.min(1800, inflight.size * (Number(lastSynthMs) > 0 ? Number(lastSynthMs) * 0.5 : 300))
          : 150;
      return computeClosedLoopRequiredSlackSec({
        minFloorSec: closedLoopMinDeadlineSec,
        queueWaitMs,
        condenseHistoryMs: condenseLatencyHistory,
        resynthHistoryMs: resynthLatencyHistory,
      });
    }

    async function prepareDubText({ text, voice, slot, seg, index, sid, signal }) {
      if (!closedLoopRecompress || engine !== "supertonic" || !sid || !seg?.source_text ||
          seg.dub_text || !(slot >= 0.45) || condenseInflightCount > 0) return "";
      const spokenUnits = (text.match(/[가-힣A-Za-z0-9]/gu) || []).length;
      if (spokenUnits <= 10 || spokenUnits / (5.5 * speed) < slot * 1.15) return "";
      const video = getVideo();
      if (!video) return "";
      const leadSeconds = () => {
        const start = getSegmentSyncStart(seg, getSubtitleOffsetSec());
        return (start - Number(video.currentTime || 0)) / Math.max(0.5, Number(video.playbackRate || 1));
      };
      if (leadSeconds() < getCurrentRequiredDeadlineSlackSec() + 2.0) return "";

      const key = buildCondenseKey(seg, index, text);
      if (condensedAttempted.has(key)) return "";
      const generationId = getGenerationId();
      const ctrl = new AbortController();
      const abort = () => ctrl.abort();
      if (signal.aborted) return "";
      signal.addEventListener("abort", abort, { once: true });
      const timer = setTimeout(abort, 1800);
      condenseInflightCount += 1;
      condenseStats.preflightAttempts += 1;
      try {
        const response = await root.fetch("/api/tts/condense-dub", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: ctrl.signal,
          body: JSON.stringify({
            source_text: normalizeSegmentText(seg.source_text),
            current_text: text,
            slot_budget_sec: slot,
            prediction_voice_id: voice,
            prediction_speed: speed,
            source_lang: String(seg.source_lang || "en"),
            target_lang: "ko",
            session_id: sid,
            generation_id: generationId,
          }),
        });
        if (!response.ok) return "";
        const outcome = await response.json();
        if (ctrl.signal.aborted || !enabled || !closedLoopRecompress ||
            getGenerationId() !== generationId || leadSeconds() < 0.75) return "";
        const current = getSegments().find((item) => item.index === seg.index);
        if (!current || current.source_text !== seg.source_text ||
            current.translated_text !== seg.translated_text || current.end_sec !== seg.end_sec) return "";

        if (outcome?.reason && !["within_budget", "prediction_unavailable", "translator_unavailable", "stale_generation", "deadline"].includes(outcome.reason)) {
          condensedAttempted.add(key);
        }
        const candidate = normalizeSegmentText(outcome?.dub_text);
        if (!outcome?.accepted || !candidate || candidate === text) return "";
        condenseStats.preflightAccepted += 1;
        return candidate;
      } catch {
        return "";
      } finally {
        clearTimeout(timer);
        signal.removeEventListener("abort", abort);
        condenseInflightCount -= 1;
      }
    }

    async function maybeCondenseAndResynth({
      text,
      resolvedVoiceId,
      maxDurationSec,
      targetDurationSec,
      reqLang,
      seg,
      rawStart,
      rawEnd,
      sid,
      segIdxHint,
      clipMeta,
      ctrl,
    }) {
      if (!closedLoopRecompress || !seg || seg.dub_text) return;
      if (!(clipMeta?.requiredSpeed >= closedLoopMinRequiredSpeed)) return;
      if (!(clipMeta?.targetDurationSec > 0 && clipMeta?.rawDurationSec > 0)) return;
      const sourceText = normalizeSegmentText(seg?.source_text || "");
      if (!sourceText) return;

      const engProfile = resolveEngineClosedLoopProfile(engine, {
        baseSpeed: speed,
        isochronousMode: Boolean(clipMeta?.isochronous),
        effectiveSpeedCap: clipMeta?.effectiveSpeedCap,
      });
      if (!engProfile.closedLoopEligible) {
        condenseStats.skippedEngine += 1;
        return;
      }

      const condenseKey = buildCondenseKey(seg, segIdxHint, text);
      if (condensedAttempted.has(condenseKey)) return;

      const vNow = getVideo();
      const offNow = Number(getSubtitleOffsetSec() || 0);
      const segStartSec = getSegmentSyncStart(seg, offNow);
      const curTime = vNow ? Number(vNow.currentTime || 0) : 0;
      const playbackRate = vNow ? Math.max(0.5, Number(vNow.playbackRate || 1)) : 1;
      const requiredSlackSec = getCurrentRequiredDeadlineSlackSec();
      const wallSlackSec = vNow ? (segStartSec - curTime) / playbackRate : requiredSlackSec + 1;
      if (vNow && wallSlackSec < requiredSlackSec) {
        condenseStats.skippedDeadline += 1;
        return;
      }

      const startGenId = getGenerationId();
      const startRevision = options.getSegmentsRevision?.();
      const segUid = seg?.index !== undefined && seg?.index !== null ? seg.index : segIdxHint;
      const origSegKey = getCuePlaybackKey(seg, segIdxHint);
      const isAlreadyQueuedOrScheduled = () => {
        if (triggeredKeys.has(origSegKey) || activeSegKey === origSegKey) return true;
        if (activeMeta && activeMeta.idx >= 0 && activeMeta.idx === segIdxHint) return true;
        if (activeMeta && seg?.index !== undefined && seg?.index !== null && activeMeta.segIndex === seg.index) {
          return true;
        }
        if (pendingQueue.some((q) => q.segKey === origSegKey)) return true;
        return false;
      };
      if (isAlreadyQueuedOrScheduled()) {
        condenseStats.skippedPrePlayback += 1;
        return;
      }

      condensedAttempted.add(condenseKey);
      condenseStats.attempts += 1;
      condenseInflightCount += 1;

      const isStaleOrPlaying = (minWallLeadSec = 0.25) => {
        if (!enabled || ctrl.signal.aborted) return true;
        if (startGenId !== null && startGenId !== undefined && getGenerationId() !== startGenId) return true;
        if (startRevision !== undefined && options.getSegmentsRevision?.() !== startRevision) return true;
        if (isAlreadyQueuedOrScheduled()) return true;
        const vCheck = getVideo();
        if (vCheck) {
          const rateCheck = Math.max(0.5, Number(vCheck.playbackRate || 1));
          const leadWallSec = (segStartSec - Number(vCheck.currentTime || 0)) / rateCheck;
          if (leadWallSec < minWallLeadSec) return true;
        }
        return false;
      };

      try {
        const tCondenseStart = Date.now();
        const condenseRes = await root.fetch("/api/tts/condense-dub", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: ctrl.signal,
          body: JSON.stringify({
            source_text: sourceText,
            current_text: text,
            slot_budget_sec: clipMeta.targetDurationSec,
            raw_duration_sec: clipMeta.rawDurationSec,
            source_lang: String(seg?.source_lang || "en"),
            target_lang: reqLang,
            session_id: sid || null,
            generation_id: startGenId !== null && startGenId !== undefined ? Number(startGenId) : null,
          }),
        });
        pushLatencySample(condenseLatencyHistory, Date.now() - tCondenseStart);
        if (!condenseRes.ok) {
          condenseStats.failed += 1;
          return;
        }
        const condenseData = await condenseRes.json();
        if (isStaleOrPlaying(0.35)) {
          condenseStats.cancelled += 1;
          return;
        }
        const candidateText = normalizeSegmentText(condenseData?.dub_text || "");
        if (!condenseData?.accepted || !candidateText || candidateText === text) {
          condenseStats.rejected += 1;
          condenseStats.rejectedQuality += 1;
          return;
        }

        const tResynthStart = Date.now();
        const res2 = await synthesizeAndDecodeSingle({
          text: candidateText,
          resolvedVoiceId,
          maxDurationSec,
          targetDurationSec,
          reqLang,
          seg,
          rawStart,
          rawEnd,
          sid,
          signal: ctrl.signal,
        });
        const resynthElapsedMs = Date.now() - tResynthStart;
        pushLatencySample(resynthLatencyHistory, res2?.clipMeta?.synthMs > 0 ? res2.clipMeta.synthMs : resynthElapsedMs);
        if (!res2.decoded || !res2.clipMeta) {
          condenseStats.failed += 1;
          return;
        }

        const adoption = evaluateClosedLoopResynthAdoption(clipMeta, res2.clipMeta, {
          effectiveCap: clipMeta.requiredRatioCap || engProfile.requiredRatioCap,
          targetSpeedThreshold: closedLoopMinRequiredSpeed,
        });
        if (!adoption.adopt) {
          condenseStats.rejected += 1;
          if (adoption.reason === "not_shorter_raw") condenseStats.rejectedNotShorter += 1;
          else if (adoption.reason === "adjusted_duration_worse") condenseStats.rejectedAdjustedWorse += 1;
          else if (adoption.reason === "insufficient_gain") condenseStats.rejectedSmallGain += 1;
          return;
        }
        if (isStaleOrPlaying(0.05)) {
          condenseStats.cancelled += 1;
          return;
        }

        const condensedClipKey = buildClipKey(
          seg,
          resolvedVoiceId,
          speed,
          maxDurationSec,
          engine,
          reqLang,
          candidateText
        );
        dubTextOverrides.set(condenseKey, candidateText);
        condensedSegKeys.add(origSegKey);
        condenseStats.accepted += 1;
        if (adoption.reason === "accepted_cap_cross") condenseStats.acceptedCapCross += 1;
        else if (adoption.reason === "accepted_target_cross") condenseStats.acceptedTargetCross += 1;
        else condenseStats.acceptedGain += 1;
        synthCount += 1;
        lastSynthMs = res2.clipMeta.synthMs;
        lastClipMeta = res2.clipMeta;
        putBufferCache(condensedClipKey, res2.decoded, res2.clipMeta);
        if (enabled) getTelemetry();
      } catch (err) {
        if (err && err.name === "AbortError") {
          condenseStats.cancelled += 1;
          throw err;
        }
        condenseStats.failed += 1;
      } finally {
        condenseInflightCount = Math.max(0, condenseInflightCount - 1);
      }
    }

    async function fetchAndDecodeClip(
      text,
      resolvedVoiceId,
      maxDurationSec,
      clipKey,
      seg = null,
      segLangOverride = null,
      segIdxHint = -1
    ) {
      const reqLang = normalizeTtsLang(segLangOverride || seg?.target_lang || lang);
      if (bufferCache.has(clipKey) || inflight.has(clipKey)) return;
      if ((failedClips.get(clipKey) || 0) > Date.now()) return;
      if (Date.now() < synthCooldownUntil) return;
      if (inflight.size >= getEffectiveMaxConcurrent()) return;
      if (!warmedUp) {
        const ready = await ensureWarmup();
        if (!ready || !enabled) return;
      }
      if (bufferCache.has(clipKey) || inflight.has(clipKey)) return;
      if (inflight.size >= getEffectiveMaxConcurrent()) return;
      if (seg) {
        const vNow = getVideo();
        if (vNow) {
          const curT = Number(vNow.currentTime || 0);
          const offNow = Number(getSubtitleOffsetSec() || 0);
          const sStart = getSegmentSyncStart(seg, offNow);
          const sEnd = Math.max(sStart + 0.4, Number(seg.end_sec || 0) + offNow);
          const pinnedSeek = isRecentSeekTarget(seg, offNow, sStart, sEnd);
          const staleGrace = pinnedSeek ? 2.5 : isGpuEngine() ? 1.6 : 0.35;
          if (curT > sEnd + staleGrace) return;
        }
      }

      const ctrl = new AbortController();
      inflight.set(clipKey, ctrl);
      if (enabled && !activeSource) {
        emitStatus("음성 합성 중...", "synth");
      }
      let wasAborted = false;
      let hadError = false;
      try {
        const sid = String(getSessionId() || "").trim();
        const rawStart = Number(seg?.start_sec);
        const rawEnd = Number(seg?.end_sec);
        const speechDuration = Number(seg?.dubbingTargetSec ?? (rawEnd - getSegmentSyncStart(seg)));
        const targetDurationSec =
          Number.isFinite(speechDuration) && speechDuration >= 0.45
            ? Number(Math.min(60, speechDuration).toFixed(3))
            : null;
        const slot = targetDurationSec > 0 && maxDurationSec > 0
          ? Math.min(targetDurationSec, maxDurationSec)
          : (targetDurationSec || maxDurationSec);
        const preparedText = reqLang === "ko" && seg
          ? await prepareDubText({ text, voice: resolvedVoiceId, slot, seg, index: segIdxHint, sid, signal: ctrl.signal })
          : "";
        if (ctrl.signal.aborted) {
          wasAborted = true;
          return;
        }
        const synthRes = await synthesizeAndDecodeSingle({
          text: preparedText || text,
          resolvedVoiceId,
          maxDurationSec,
          targetDurationSec,
          reqLang,
          seg,
          rawStart,
          rawEnd,
          sid,
          signal: ctrl.signal,
        });
        if (synthRes.status === 204) {
          putBufferCache(clipKey, null);
          return;
        }
        if (synthRes.errorRes) {
          hadError = true;
          const errMsg = await extractResponseError(synthRes.errorRes, "TTS 합성 실패");
          failedClips.set(clipKey, Date.now() + 10000);
          if (synthRes.status >= 500) {
            synthCooldownUntil = Date.now() + 6000;
          }
          notifyError(errMsg);
          if (enabled && !activeSource) {
            emitStatus("더빙 오류", "error", errMsg);
          }
          return;
        }
        if (!synthRes.decoded || !synthRes.clipMeta) return;
        const { decoded, clipMeta } = synthRes;
        synthCount += 1;
        lastSynthMs = clipMeta.synthMs;
        lastClipMeta = clipMeta;
        putBufferCache(clipKey, decoded, clipMeta);
        if (enabled) getTelemetry();
        failedClips.delete(clipKey);
        warmedUp = true;

        if (!preparedText) await maybeCondenseAndResynth({
          text,
          resolvedVoiceId,
          maxDurationSec,
          targetDurationSec,
          reqLang,
          seg,
          rawStart,
          rawEnd,
          sid,
          segIdxHint,
          clipMeta,
          ctrl,
        });
      } catch (err) {
        if (err && err.name === "AbortError") {
          wasAborted = true;
          return;
        }
        hadError = true;
        const errMsg = err?.message || "TTS 네트워크 오류";
        failedClips.set(clipKey, Date.now() + 8000);
        notifyError(errMsg);
        if (enabled && !activeSource) {
          emitStatus("더빙 오류", "error", errMsg);
        }
      } finally {
        inflight.delete(clipKey);
        if (enabled && !wasAborted && !hadError) {
          const v = getVideo();
          if (v) {
            tick();
            schedulePrefetch(Number(v.currentTime || 0));
          }
        }
        if (enabled && !activeSource && !testSampleSource && inflight.size === 0 && !hadError) {
          emitStatus("더빙 대기 중", "ready");
        }
      }
    }

    function schedulePrefetch(currentTime) {
      if (!enabled) return;
      if (!warmedUp) {
        void ensureWarmup();
        return;
      }
      if (Date.now() < synthCooldownUntil) return;
      const maxConc = getEffectiveMaxConcurrent();
      if (inflight.size >= maxConc) return;
      const segments = getSegments();
      if (!segments.length) return;
      const offsetSec = Number(getSubtitleOffsetSec() || 0);
      const indices = selectPrefetchIndices(segments, currentTime, 30, offsetSec, 8);
      const nowMs = Date.now();
      const gpuMode = isGpuEngine();
      const seekPinRef =
        (recentSeekPin && nowMs - recentSeekPin.atMs <= 4500 ? recentSeekPin : null) ||
        seekSplitBoundary;
      const seekExplicitIdx =
        seekPinRef && seekPinRef.targetSegIndex != null
          ? segments.findIndex((s) => s && s.index === seekPinRef.targetSegIndex)
          : -1;
      for (let pos = 0; pos < indices.length; pos += 1) {
        if (inflight.size >= maxConc) break;
        const idx = indices[pos];
        if (seekExplicitIdx >= 0 && idx < seekExplicitIdx) continue;
        const seg = segments[idx];
        if (seekPinRef && pos + 1 < indices.length && idx !== seekExplicitIdx) {
          const rStart = Number(seg?.start_sec || 0) + offsetSec;
          const rEnd = Number(seg?.end_sec || 0) + offsetSec;
          if (rStart < seekPinRef.timeSec - 0.25 && rEnd <= seekPinRef.timeSec + 0.05) {
            continue;
          }
        }
        const text = resolveEffectiveTtsText(segments, idx, offsetSec);
        if (!text) continue;
        const cap = computeSlotMaxDuration(segments, idx, offsetSec);
        const segVoice = resolveScopedVoice(seg);
        const segLang = normalizeTtsLang(seg?.target_lang || lang);
        const clipKey = buildClipKey(seg, segVoice, speed, cap, engine, segLang, text);
        if (bufferCache.has(clipKey) || inflight.has(clipKey)) continue;
        if ((failedClips.get(clipKey) || 0) > nowMs) continue;
        if (gpuMode && pos + 1 < indices.length) {
          const sEnd = Math.max(getSegmentSyncStart(seg, offsetSec) + 0.4, Number(seg?.end_sec || 0) + offsetSec);
          if (sEnd < Number(currentTime || 0) + 0.45) continue;
        }
        void fetchAndDecodeClip(text, segVoice, cap, clipKey, seg, segLang, idx);
      }
    }

    function playBufferForSegment(
      segKey,
      buffer,
      offsetSec,
      playbackRate,
      activeVoiceLabel = "",
      metaIdx = -1,
      segMeta = null,
      scheduleDelaySec = 0
    ) {
      const ctx = ensureAudioGraph(true);
      if (!ctx || !ttsGain || !buffer) return;
      if (ctx.state === "suspended") {
        ctx.resume().catch(() => {});
      }
      stopActivePlayback(false, false);
      if (condensedSegKeys.has(segKey) && !playedCondensedSegKeys.has(segKey)) {
        playedCondensedSegKeys.add(segKey);
        condenseStats.playedCondensedCount += 1;
      }
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      const effRate = Math.max(0.5, Math.min(2.0, Number(playbackRate || 1)));
      src.playbackRate.value = effRate;
      src.connect(ttsGain);
      activeSource = src;
      activeSegKey = segKey;
      const startOffset = Math.max(0, Math.min(Math.max(0, Number(buffer.duration || 0) - 0.05), offsetSec));
      const delaySec = Math.max(0, Math.min(0.65, Number(scheduleDelaySec || 0)));
      const audioStartSec = Number(ctx.currentTime || 0) + delaySec;
      const curVidRate = Math.max(0.5, Math.min(2.0, Number(getVideo()?.playbackRate || 1)));
      activeMeta = {
        idx: metaIdx,
        segIndex: segMeta?.segIndex ?? null,
        sStart: Number(segMeta?.sStart || 0),
        sEnd: Number(segMeta?.sEnd || 0),
        sSlotEnd: Number(segMeta?.sSlotEnd || segMeta?.sEnd || 0),
        segKey,
        audioStartSec,
        lastAudioSec: audioStartSec,
        bufferPosSec: startOffset,
        bufferDurationSec: Number(buffer.duration || 0),
        startOffsetSec: startOffset,
        playbackRate: effRate,
        baseVideoRate: Number(segMeta?.baseVideoRate || curVidRate),
        segVoice: activeVoiceLabel,
      };
      recentSeekPin = null;
      const handoffFloor = getPlaybackFloor();
      const statusTxt = activeVoiceLabel ? `더빙 중 · ${activeVoiceLabel}` : "더빙 재생 중";
      emitStatus(statusTxt, "speaking");
      notifySpeakingSegment();

      src.onended = () => {
        if (activeSource !== src) return;
        notifyCueAudioStarted();
        activeSource = null;
        activeSegKey = "";
        activeMeta = null;
        onCueAudioEnd();

        // 직후 1개 대기 대사만 허용하되, 앞 대사가 일찍 끝나면 정시까지 예약 대기, 지연되면 가속 추격
        while (pendingQueue.length > 0 && enabled) {
          const nextItem = pendingQueue.shift();
          const video = getVideo();
          if (!video || video.paused || video.ended || (video.readyState !== undefined && video.readyState < 3)) {
            continue;
          }
          const offsetNow = Number(getSubtitleOffsetSec() || 0);
          const curTime = Number(video.currentTime || 0);
          const sStart = getSegmentSyncStart(nextItem.seg, offsetNow);
          const sEnd = Math.max(sStart + 0.4, Number(nextItem.seg?.end_sec || 0) + offsetNow);
          const curSegments = getSegments();
          const refreshedSlotEnd =
            Array.isArray(curSegments) && nextItem.idx >= 0 && nextItem.idx < curSegments.length
              ? computePlaybackSlotEnd(curSegments, nextItem.idx, offsetNow)
              : 0;
          const sSlotEnd = Math.max(sEnd, Number(nextItem.slotEnd || 0), refreshedSlotEnd);
          const earlySec = Math.max(0, sStart - curTime);
          const lagSec = Math.max(0, curTime - sStart);
          const remainingSlot = sSlotEnd - curTime;
          const clipDur = Number(nextItem.decoded?.duration || 0);
          const videoRateNow = Math.max(0.5, Math.min(2.0, Number(video.playbackRate || 1)));
          const earlyDelayAudioSec = earlySec / videoRateNow;
          // 다음 발화까지 > 0.35초 여유가 남아 있으면 조기 발화하지 않고 일반 tick() 정시 예약에 위임
          if (earlySec > 0.35) {
            continue;
          }
          const minNeededTime = clipDur / Math.min(2.0, videoRateNow * 1.55);
          const gpuMode = isGpuEngine();
          const maxHandOffLag = gpuMode ? 3.0 : 0.75;
          const minHandOffSlot = gpuMode ? -0.8 : 0.35;
          const slotSlack = gpuMode ? 1.8 : 0.25;
          if (lagSec <= maxHandOffLag && remainingSlot >= minHandOffSlot && minNeededTime <= remainingSlot + slotSlack) {
            markSegmentTriggered(nextItem.seg, nextItem.segKey);
            const catchRate = computeCatchupRate(videoRateNow, lagSec, Math.max(0.35, remainingSlot), clipDur);
            playBufferForSegment(
              nextItem.segKey,
              nextItem.decoded,
              0,
              catchRate,
              nextItem.voiceLabel,
              nextItem.idx,
              { segIndex: nextItem.seg?.index ?? null, sStart, sEnd, sSlotEnd },
              earlyDelayAudioSec
            );
            return;
          }
        }

        setDucked(false);
        notifySpeakingSegment();
        if (enabled && !testSampleSource) emitStatus("더빙 대기 중", "ready");
      };

      try {
        src.start(audioStartSec, startOffset);
        if (Number.isFinite(handoffFloor) && delaySec > 0.004) {
          setTimeout(() => { if (activeSource === src) notifyCueAudioStarted(); }, delaySec * 1000);
        } else if (!Number.isFinite(handoffFloor)) {
          setDucked(true);
        }
        notifyCueAudioStarted();
      } catch {
        triggeredKeys.delete(segKey);
        stopActivePlayback(true);
      }
    }

    function notifyCueAudioStarted() {
      if (!activeMeta || activeMeta.audioStarted || audioCtx?.state === "suspended" ||
          Number(audioCtx?.currentTime || 0) < activeMeta.audioStartSec) return;
      activeMeta.audioStarted = true;
      setDucked(true);
      onCueAudioStart();
    }

    function findReadyRecentGpuSegment(segments, t, offsetSec, maxSearchIdx) {
      const hi = Math.min(segments.length - 1, Math.max(0, maxSearchIdx));
      for (let i = hi; i >= 0 && i >= hi - 2; i -= 1) {
        const cand = segments[i];
        const cStart = getSegmentSyncStart(cand, offsetSec);
        const cEnd = Math.max(cStart + 0.4, Number(cand?.end_sec || 0) + offsetSec);
        if (cStart > t + 0.05) continue;
        if (t - cEnd > 2.4) break;
        const cText = resolveSegmentTtsText(segments, i, offsetSec);
        if (!cText) continue;
        const cCap = computeSlotMaxDuration(segments, i, offsetSec);
        const cVoice = resolveScopedVoice(cand);
        const cClipKey = buildClipKey(cand, cVoice, speed, cCap, engine, lang, cText);
        const cSegKey = getCuePlaybackKey(cand, i);
        if (!triggeredKeys.has(cSegKey) && bufferCache.get(cClipKey)) {
          return i;
        }
      }
      return -1;
    }

    function tick() {
      applyGainTargets(false);
      if (!enabled) return;
      if (isPlaybackStaged()) {
        if (activeSource) stopActivePlayback(true);
        const video = getVideo();
        if (video && !video.seeking) schedulePrefetch(Number(video.currentTime || 0));
        return;
      }
      const video = getVideo();
      if (!video) return;
      const t = Number(video.currentTime || 0);

      // The video seeking event handles forward seeks. A delayed tick can also move forward by seconds.
      if (lastObservedTime >= 0 && t < lastObservedTime - 1.0) {
        handleSeek();
      }
      lastObservedTime = t;

      schedulePrefetch(t);
      if (!warmedUp) {
        return;
      }

      const videoReady = video.readyState === undefined || Number(video.readyState) >= 3;
      if (video.ended) {
        pausedResume = null;
        if (activeSource || pendingQueue.length > 0) stopActivePlayback(true);
        return;
      }
      if (video.paused || !videoReady) {
        if (activeSource) {
          snapshotPausedResume(t);
        }
        if (activeSource || pendingQueue.length > 0) stopActivePlayback(true);
        return;
      }
      notifyCueAudioStarted();

      if (pausedResume) {
        const sameSpot = Math.abs(t - pausedResume.videoTime) <= 0.85;
        const maxResumeEnd = Math.max(pausedResume.sEnd, pausedResume.sSlotEnd) + (isGpuEngine() ? 2.2 : 0.65);
        if (sameSpot && t <= maxResumeEnd && pausedResume.buffer) {
          const resume = pausedResume;
          pausedResume = null;
          triggeredKeys.add(resume.segKey);
          const videoRateNow = Math.max(0.5, Math.min(2.0, Number(video.playbackRate || 1)));
          const remSlot = Math.max(0.35, Number(resume.sSlotEnd || resume.sEnd || t + 1) - t);
          const remAudio = Math.max(0.1, Number(resume.buffer.duration || 0) - resume.offsetSec);
          const resumeRate = computeCatchupRate(videoRateNow, 0, remSlot, remAudio);
          playBufferForSegment(
            resume.segKey,
            resume.buffer,
            resume.offsetSec,
            resumeRate,
            resume.voiceLabel,
            resume.idx,
            {
              segIndex: resume.segIndex,
              sStart: resume.sStart,
              sEnd: resume.sEnd,
              sSlotEnd: resume.sSlotEnd,
            },
            0
          );
          return;
        }
        pausedResume = null;
      }

      const segments = getSegments();
      if (!segments.length) return;
      const offsetSec = Number(getSubtitleOffsetSec() || 0);
      const gpuMode = isGpuEngine();
      const handoffFloor = getPlaybackFloor();
      const hasHandoffFloor = Number.isFinite(handoffFloor);
      const eligibleStart = hasHandoffFloor ? Math.max(handoffFloor, t - 0.18) : -Infinity;
      const seekPinActive = Boolean(!hasHandoffFloor && recentSeekPin && Date.now() - recentSeekPin.atMs <= 4500);
      let idx = findActiveSegmentIndex(segments, t, offsetSec, 0.2);
      if (idx < 0 && !activeSource && !hasHandoffFloor && (gpuMode || seekPinActive)) {
        idx = findActiveSegmentIndex(segments, t, offsetSec, seekPinActive ? 2.2 : 2.4);
      }
      if (seekPinActive && !activeSource) {
        const pin = recentSeekPin.timeSec;
        const targetSegIdx = recentSeekPin.targetSegIndex;
        let resolvedSeekIdx = -1;
        if (targetSegIdx != null) {
          const explicitIdx = segments.findIndex((s) => s && s.index === targetSegIdx);
          if (explicitIdx >= 0) {
            const expSeg = segments[explicitIdx];
            const expRawStart = Number(expSeg?.start_sec || 0) + offsetSec;
            const expEnd = Math.max(getSegmentSyncStart(expSeg, offsetSec) + 0.4, Number(expSeg?.end_sec || 0) + offsetSec);
            if (t >= expRawStart - 0.85 && t <= expEnd + 2.2) {
              resolvedSeekIdx = explicitIdx;
            }
          }
        }
        if (resolvedSeekIdx >= 0) {
          idx = resolvedSeekIdx;
        } else if (idx >= 0) {
          const picked = segments[idx];
          const pickedRawStart = Number(picked?.start_sec || 0) + offsetSec;
          const pickedEnd = Math.max(getSegmentSyncStart(picked, offsetSec) + 0.4, Number(picked?.end_sec || 0) + offsetSec);
          if (pickedRawStart < pin - 0.15 && idx + 1 < segments.length) {
            const nxt = segments[idx + 1];
            const nxtRawStart = Number(nxt?.start_sec || 0) + offsetSec;
            const nxtSyncStart = getSegmentSyncStart(nxt, offsetSec);
            if ((Math.abs(nxtRawStart - pin) <= 0.35 || pickedEnd <= pin + 0.12) &&
                nxtRawStart >= pin - 0.35 && nxtSyncStart <= t + 0.85) {
              idx = idx + 1;
            }
          }
        } else {
          const candList = selectPrefetchIndices(segments, Math.max(0, t - 0.4), 3, offsetSec, 3);
          for (const candIdx of candList) {
            const cand = segments[candIdx];
            const candRawStart = Number(cand?.start_sec || 0) + offsetSec;
            const candSyncStart = getSegmentSyncStart(cand, offsetSec);
            const candEnd = Math.max(candSyncStart + 0.4, Number(cand?.end_sec || 0) + offsetSec);
            if (candRawStart <= pin + 0.25 && candEnd >= pin - 0.1 && candSyncStart - t <= 0.65) {
              idx = candIdx;
              break;
            }
          }
        }
      }
      const lookIdx = findActiveSegmentIndex(segments, t + PRE_SCHEDULE_SEC, offsetSec, 0.2);
      if (lookIdx >= 0 && lookIdx !== idx && !activeSource) {
        if (idx < 0) {
          idx = lookIdx;
        } else {
          const curSeg = segments[idx];
          const curKey = getCuePlaybackKey(curSeg, idx);
          const lookStart = getSegmentSyncStart(segments[lookIdx], offsetSec);
          if ((triggeredKeys.has(curKey) || getSegmentSyncStart(curSeg, offsetSec) < eligibleStart) &&
              lookStart >= eligibleStart && lookStart - t >= 0 && lookStart - t <= PRE_SCHEDULE_SEC) {
            idx = lookIdx;
          }
        }
      }
      if (idx < 0) return;

      let seg = segments[idx];
      if (getSegmentSyncStart(seg, offsetSec) < eligibleStart) return;
      let text = resolveEffectiveTtsText(segments, idx, offsetSec);
      if (!text) return;

      let cap = computeSlotMaxDuration(segments, idx, offsetSec);
      let segVoice = resolveScopedVoice(seg);
      let segLang = normalizeTtsLang(seg?.target_lang || lang);
      let clipKey = buildClipKey(seg, segVoice, speed, cap, engine, segLang, text);
      let segKey = getCuePlaybackKey(seg, idx);
      const videoRate = Math.max(0.5, Math.min(2.0, Number(video.playbackRate || 1)));
      let segStart = getSegmentSyncStart(seg, offsetSec);
      let segEnd = Math.max(segStart + 0.4, Number(seg.end_sec || 0) + offsetSec);
      let slotEnd = Math.max(segEnd, computePlaybackSlotEnd(segments, idx, offsetSec));

      if (activeSource && activeSegKey === segKey) {
        if (activeMeta) {
          activeMeta.idx = idx;
          activeMeta.sSlotEnd = slotEnd;
          const prevVideoRate = Math.max(0.5, Math.min(2.0, Number(activeMeta.baseVideoRate || videoRate)));
          if (Math.abs(prevVideoRate - videoRate) > 0.02 && t <= slotEnd) {
            activeMeta.baseVideoRate = videoRate;
            setActivePlaybackRate(activeSource, videoRate);
          }
        }
        notifySpeakingSegment();
        return;
      }

      // 이전 대사가 아직 말하고 있는 중이면 누적 드리프트 상한 이내에서 완결 후 1개 이어 말하기
      const isActiveEarlierSeg = Boolean(
        activeSource &&
          activeMeta &&
          activeMeta.idx >= 0 &&
          activeSegKey !== segKey &&
          (Number(activeMeta.sStart || 0) < segStart - 0.04 || activeMeta.idx < idx)
      );
      if (isActiveEarlierSeg) {
        const remaining = getActiveRemainingSec();
        const prevSlotEnd = Number(activeMeta.sSlotEnd || activeMeta.sEnd || 0);
        const pastPrevEnd = prevSlotEnd > 0 ? t - prevSlotEnd : 0;
        const maxRem = gpuMode ? 4.8 : 2.2;
        const maxPastEnd = gpuMode ? (bufferCache.has(clipKey) ? 2.8 : 4.5) : 0.85;
        const maxQueueLag = gpuMode ? 2.8 : 0.65;
        if (remaining > 0.03 && remaining <= maxRem && pastPrevEnd <= maxPastEnd) {
          const next2Seg = idx + 1 < segments.length ? segments[idx + 1] : null;
          const nextAvailSpan = (next2Seg
            ? Math.max(segEnd, getSegmentSyncStart(next2Seg, offsetSec) - 0.06)
            : segEnd + 0.35) - segStart;
          const nextSpeechNeed = estimateSegmentSpeechSec(seg, speed) || Math.max(0.45, (segEnd - segStart) * 0.82);
          const nextHeadroom = nextAvailSpan - nextSpeechNeed;
          if (remaining > 0.20 && nextHeadroom < Math.max(0.22, remaining * 0.65)) {
            const gentleCatch = Math.min(
              2.0,
              videoRate * MAX_PITCH_SAFE_MULTIPLIER,
              Math.max(activeMeta.playbackRate, videoRate * MAX_PITCH_SAFE_MULTIPLIER)
            );
            setActivePlaybackRate(activeSource, gentleCatch);
          }
          if (triggeredKeys.has(segKey) || pendingQueue.some((q) => q.segKey === segKey)) {
            return;
          }
          if (!bufferCache.has(clipKey)) {
            if (!inflight.has(clipKey)) {
              void fetchAndDecodeClip(text, segVoice, cap, clipKey, seg, segLang, idx);
            }
            return;
          }
          const queuedDecoded = bufferCache.get(clipKey);
          if (queuedDecoded === null) {
            markSegmentTriggered(seg, segKey);
            return;
          }
          // 누적 지연 방지를 위해 직후 1개 세그먼트만 대기열 허용 (중복 트리거 방지를 위해 큐 진입과 동시에 후속 인덱스 보호)
          if (pendingQueue.length < 1 && t - segStart <= maxQueueLag) {
            const gMark = genderMarkForVoice(segVoice, seg?.speaker_gender);
            pendingQueue.push({
              idx,
              seg,
              segKey,
              decoded: queuedDecoded,
              voiceLabel: `${gMark} ${segVoice}`,
              slotEnd,
            });
          }
          return;
        }
      }

      // Finish the audible line even when the next cue is too late to queue.
      if (activeSource) return;

      if (triggeredKeys.has(segKey)) return;

      if (!bufferCache.has(clipKey)) {
        if (!inflight.has(clipKey)) {
          void fetchAndDecodeClip(text, segVoice, cap, clipKey, seg, segLang, idx);
        }
        if (gpuMode && !hasHandoffFloor && !activeSource && idx > 0) {
          const readyPrevIdx = findReadyRecentGpuSegment(segments, t, offsetSec, idx - 1);
          if (readyPrevIdx >= 0) {
            idx = readyPrevIdx;
            seg = segments[idx];
            text = resolveEffectiveTtsText(segments, idx, offsetSec);
            cap = computeSlotMaxDuration(segments, idx, offsetSec);
            segVoice = resolveScopedVoice(seg);
            segLang = normalizeTtsLang(seg?.target_lang || lang);
            clipKey = buildClipKey(seg, segVoice, speed, cap, engine, segLang, text);
            segKey = getCuePlaybackKey(seg, idx);
            segStart = getSegmentSyncStart(seg, offsetSec);
            segEnd = Math.max(segStart + 0.4, Number(seg.end_sec || 0) + offsetSec);
            slotEnd = Math.max(segEnd, computePlaybackSlotEnd(segments, idx, offsetSec));
          } else {
            return;
          }
        } else {
          return;
        }
      }

      const decoded = bufferCache.get(clipKey);
      if (decoded === null) {
        markSegmentTriggered(seg, segKey);
        return;
      }

      const pinnedSeek = !hasHandoffFloor && isRecentSeekTarget(seg, offsetSec, segStart, segEnd);
      const leadSec = Math.max(0, segStart - t);
      const rawElapsed = Math.max(0, t - segStart);
      if (pinnedSeek) {
        const maxSeekLagSec = Math.max(Number(decoded.duration || 0) + 1.8, (slotEnd - segStart) + 1.5, 2.5);
        if (rawElapsed >= maxSeekLagSec) {
          markSegmentTriggered(seg, segKey);
          return;
        }
      } else if (gpuMode) {
        const maxGpuLagSec = Math.max(Number(decoded.duration || 0) + 1.8, (slotEnd - segStart) + 1.8);
        if (rawElapsed >= maxGpuLagSec) {
          markSegmentTriggered(seg, segKey);
          return;
        }
      } else if (rawElapsed >= decoded.duration - 0.12) {
        markSegmentTriggered(seg, segKey);
        return;
      }

      const scheduleDelaySec = leadSec > 0.004 ? leadSec / videoRate : 0;

      markSegmentTriggered(seg, segKey);
      const genderMark = genderMarkForVoice(segVoice, seg?.speaker_gender);
      const effectiveSlotEnd = cap > 0 ? Math.max(slotEnd, segStart + cap) : slotEnd;
      const remainingSlot = Math.max(0.3, effectiveSlotEnd - Math.max(t, segStart));
      const lagForRate = rawElapsed > NO_CLIP_LATE_TOLERANCE_SEC ? rawElapsed * 0.45 : rawElapsed;
      const playRate = computeCatchupRate(
        videoRate,
        lagForRate,
        remainingSlot,
        Math.max(0.1, decoded.duration)
      );
      playBufferForSegment(
        segKey,
        decoded,
        0,
        playRate,
        `${genderMark} ${segVoice}`,
        idx,
        {
          segIndex: seg?.index ?? null,
          sStart: segStart,
          sEnd: segEnd,
          sSlotEnd: slotEnd,
        },
        scheduleDelaySec
      );
    }

    function handleSeek(seekOpts = {}) {
      pausedResume = null;
      stopActivePlayback(true);
      const v = getVideo();
      const rawTargetSec = Number.isFinite(Number(seekOpts?.seekTargetSec))
        ? Number(seekOpts.seekTargetSec)
        : Number(v?.currentTime || 0);
      const safeRawTarget = Math.max(0, Number.isFinite(rawTargetSec) ? rawTargetSec : 0);
      const explicitSegIdx =
        seekOpts && seekOpts.targetSegIndex !== undefined && seekOpts.targetSegIndex !== null &&
        Number.isFinite(Number(seekOpts.targetSegIndex))
          ? Number(seekOpts.targetSegIndex)
          : null;
      const keepRecentPin = Boolean(
        explicitSegIdx === null &&
        recentSeekPin &&
        recentSeekPin.targetSegIndex != null &&
        Date.now() - recentSeekPin.atMs <= 1800 &&
        Math.abs(safeRawTarget - recentSeekPin.timeSec) <= 1.2
      );
      const pinTime = keepRecentPin ? recentSeekPin.timeSec : safeRawTarget;
      const pinSegIndex = keepRecentPin ? recentSeekPin.targetSegIndex : explicitSegIdx;
      recentSeekPin = {
        timeSec: pinTime,
        targetSegIndex: pinSegIndex,
        atMs: Date.now(),
      };
      seekSplitBoundary = {
        timeSec: pinTime,
        targetSegIndex: pinSegIndex,
      };
      planned = null;
      const segments = getSegments();
      const hasAnchor = (v || Number.isFinite(Number(seekOpts?.seekTargetSec)) || keepRecentPin) && segments.length > 0;
      if (seekOpts?.abortAll || !hasAnchor) {
        abortAllInflight();
      } else {
        abortStaleInflightForTime(pinTime);
      }
      triggeredKeys.clear();
      resetTelemetryRate();
      if (enabled && warmedUp && !seekOpts?.skipPrefetch) {
        schedulePrefetch(pinTime);
      }
    }

    function refreshPrefetch() {
      planned = null;
      if (!enabled) return;
      const video = getVideo();
      const curTime = Number(video?.currentTime || 0);
      // 현재·예정 세그먼트 키와 일치하는 inflight 요청은 취소하지 않고 구식 성우/과거 키만 중단
      abortStaleInflightForTime(curTime);
      schedulePrefetch(curTime);
    }

    function setEnabled(nextEnabled) {
      enabled = Boolean(nextEnabled);
      if (enabled) {
        const ctx = ensureAudioGraph(true);
        if (ctx && ctx.state === "suspended") {
          ctx.resume().catch(() => {});
        }
        void ensureWarmup();
        tick();
      } else {
        recentSeekPin = null;
        seekSplitBoundary = null;
        pausedResume = null;
        stopActivePlayback(true);
        abortAllInflight();
        triggeredKeys.clear();
        resetTelemetryRate();
        applyGainTargets(true);
        if (!testSampleSource) {
          emitStatus("꺼짐", "idle");
        }
      }
    }

    function updateConfig(next = {}) {
      let voiceOrSpeedChanged = false;
      let engineChanged = false;
      if (next.engine !== undefined) {
        const nextEngine = normalizeEngineId(next.engine);
        if (nextEngine !== engine) {
          engine = nextEngine;
          warmedUp = false;
          warmupPromise = null;
          warmupCooldownUntil = 0;
          synthCooldownUntil = 0;
          lastErrorMessage = "";
          bufferCache.clear();
          failedClips.clear();
          speakerVoiceOverrides.clear();
          dubTextOverrides.clear();
          condensedAttempted.clear();
          condenseLatencyHistory.length = 0;
          resynthLatencyHistory.length = 0;
          voiceOrSpeedChanged = true;
          engineChanged = true;
        }
      }
      if (next.voiceId !== undefined && String(next.voiceId) !== voiceId) {
        voiceId = String(next.voiceId || "auto");
        voiceOrSpeedChanged = true;
      }
      if (next.femaleVoiceId !== undefined) {
        const nextFemale = isValidConcreteVoiceId(next.femaleVoiceId, "supertonic")
          ? String(next.femaleVoiceId).trim().toUpperCase()
          : "F2";
        if (nextFemale !== femaleVoiceId) {
          femaleVoiceId = nextFemale;
          voiceOrSpeedChanged = true;
        }
      }
      if (next.maleVoiceId !== undefined) {
        const nextMale = isValidConcreteVoiceId(next.maleVoiceId, "supertonic")
          ? String(next.maleVoiceId).trim().toUpperCase()
          : "M3";
        if (nextMale !== maleVoiceId) {
          maleVoiceId = nextMale;
          voiceOrSpeedChanged = true;
        }
      }
      if (next.speed !== undefined && Math.abs(Number(next.speed) - speed) > 0.005) {
        speed = Math.max(0.75, Math.min(1.55, Number(next.speed) || 1.08));
        voiceOrSpeedChanged = true;
      }
      if (next.lang !== undefined) {
        const nextLang = normalizeTtsLang(next.lang);
        if (nextLang !== lang) {
          lang = nextLang;
          voiceOrSpeedChanged = true;
        }
      }
      if (next.closedLoopRecompress !== undefined) {
        closedLoopRecompress = Boolean(next.closedLoopRecompress);
      }
      if (next.isochronousMode !== undefined) {
        const nextIso = next.isochronousMode === null ? null : Boolean(next.isochronousMode);
        if (nextIso !== isochronousMode) {
          isochronousMode = nextIso;
          bufferCache.clear();
          failedClips.clear();
          dubTextOverrides.clear();
          condensedAttempted.clear();
          voiceOrSpeedChanged = true;
        }
      }
      if (next.duckLevel !== undefined) {
        duckLevel = Math.max(0, Math.min(1, Number(next.duckLevel)));
        applyGainTargets(false);
      }
      if (next.ttsVolume !== undefined) {
        ttsVolume = Math.max(0, Math.min(2.0, Number(next.ttsVolume)));
        applyGainTargets(false);
      }
      if (voiceOrSpeedChanged) {
        synthCooldownUntil = 0;
        pausedResume = null;
        stopActivePlayback(true);
        abortAllInflight();
        triggeredKeys.clear();
        dubTextOverrides.clear();
        condensedAttempted.clear();
        if (enabled) {
          if (engineChanged) void ensureWarmup();
          tick();
        }
      }
    }

    function resetMedia() {
      planned = null;
      recentSeekPin = null;
      seekSplitBoundary = null;
      pausedResume = null;
      stopActivePlayback(true);
      abortAllInflight();
      triggeredKeys.clear();
      dubTextOverrides.clear();
      condensedAttempted.clear();
      lastObservedTime = -1;
      applyGainTargets(true);
    }

    async function playTestSample(sampleText = null) {
      const resolvedSample =
        sampleText && String(sampleText).trim()
          ? String(sampleText)
          : DEFAULT_TEST_TEXT_BY_LANG[normalizeTtsLang(lang)] || DEFAULT_TEST_TEXT;
      synthCooldownUntil = 0;
      const ctx = ensureAudioGraph(true);
      if (ctx && ctx.state === "suspended") {
        await ctx.resume().catch(() => {});
      }
      if (!warmedUp) {
        warmupCooldownUntil = 0;
        const ready = await ensureWarmup();
        if (!ready) {
          throw new Error(lastErrorMessage || "TTS 모델 로드에 실패했습니다.");
        }
      }
      let testVoice = voiceId;
      const testLow = String(voiceId || "").trim().toLowerCase();
      if (engine === "qwen3_clone") {
        testVoice = "clone";
      } else if (testLow === "female") {
        testVoice = femaleVoiceId;
      } else if (testLow === "male") {
        testVoice = maleVoiceId;
      } else if (testLow === "auto") {
        if (engine === "edge_tts") {
          testVoice = (testSampleTurn % 2 === 0) ? "ko-KR-SunHiNeural" : "ko-KR-InJoonNeural";
        } else if (engine === "qwen3") {
          testVoice = (testSampleTurn % 2 === 0) ? "sohee" : "ryan";
        } else {
          testVoice = (testSampleTurn % 2 === 0) ? femaleVoiceId : maleVoiceId;
        }
        testSampleTurn += 1;
      }
      const gMark = genderMarkForVoice(testVoice);
      emitStatus("샘플 음성 생성 중...", "synth");
      const sid = String(getSessionId() || "").trim();
      const res = await root.fetch("/api/tts/synthesize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: resolvedSample,
          engine,
          voice_id: testVoice,
          lang,
          speed,
          session_id: sid || null,
          speaker: engine === "qwen3_clone" ? "S1" : null,
        }),
      });
      if (!res.ok) {
        const errMsg = await extractResponseError(res, "TTS 테스트 실패");
        emitStatus("더빙 오류", "error", errMsg);
        throw new Error(errMsg);
      }
      const arrBuf = await res.arrayBuffer();
      const decoded = await ctx.decodeAudioData(arrBuf);
      if (ctx.state === "suspended") {
        await ctx.resume().catch(() => {});
      }
      // 테스트 샘플은 영상 로드/일시정지/음소거 상태와 무관한 독립 AudioBufferSource로 재생해
      // tick()의 video.paused 정리 로직에 의해 중단되지 않도록 함
      stopTestSamplePlayback();
      if (!testSampleGain && typeof ctx.createGain === "function") {
        testSampleGain = ctx.createGain();
        testSampleGain.gain.value = Math.max(0.2, Math.min(2.0, ttsVolume));
        testSampleGain.connect(ttsOutputNode || ctx.destination);
      }
      const sampleSrc = ctx.createBufferSource();
      sampleSrc.buffer = decoded;
      const outGain = testSampleGain || ttsGain || ttsOutputNode || ctx.destination;
      sampleSrc.connect(outGain);
      if (testSampleGain) {
        testSampleGain.gain.setTargetAtTime(Math.max(0.2, Math.min(2.0, ttsVolume)), ctx.currentTime, 0.01);
      }
      testSampleSource = sampleSrc;
      emitStatus(`테스트 · ${gMark} ${testVoice}`, "speaking");
      sampleSrc.onended = () => {
        if (testSampleSource !== sampleSrc) return;
        testSampleSource = null;
        if (!activeSource) {
          emitStatus(enabled ? "더빙 대기 중" : "꺼짐", enabled ? "ready" : "idle");
        }
      };
      try {
        sampleSrc.start(0);
      } catch {
        stopTestSamplePlayback();
      }
      return {
        engine,
        voiceId: testVoice,
        durationSec: Number(res.headers.get("X-Substream-TTS-Duration") || decoded.duration || 0),
        speed: Number(res.headers.get("X-Substream-TTS-Speed") || speed),
      };
    }

    function setSpeakerOverride(speakerLabel, nextVoice) {
      const spk = String(speakerLabel || "").trim().toUpperCase();
      if (!spk) return;
      if (isValidConcreteVoiceId(nextVoice, engine)) {
        const normalizedVoice =
          engine === "edge_tts"
            ? canonicalEdgeVoiceId(nextVoice)
            : engine === "qwen3"
              ? String(nextVoice).trim().toLowerCase()
              : String(nextVoice).trim().toUpperCase();
        speakerVoiceOverrides.set(spk, normalizedVoice);
      } else {
        speakerVoiceOverrides.delete(spk);
      }
      pausedResume = null;
      stopActivePlayback(true);
      abortAllInflight();
      triggeredKeys.clear();
      if (enabled) tick();
    }

    function clearSpeakerOverrides() {
      speakerVoiceOverrides.clear();
      pausedResume = null;
      stopActivePlayback(true);
      abortAllInflight();
      triggeredKeys.clear();
      if (enabled) tick();
    }

    /**
     * 사용자가 자막이나 화자/성별을 실시간 교정했을 때 해당 구간의 프리페치/재생 잠금 캐시를 무효화하고 즉시 재합성합니다.
     */
    function invalidateSegments(indices = null, { clearAudioCache = true } = {}) {
      const prevTimeline = Array.isArray(planned?.timeline) ? planned.timeline : [];
      planned = null;
      resetTelemetryRate();
      const rawTargetSet = indices instanceof Set
        ? new Set(Array.from(indices, (n) => String(n)))
        : Array.isArray(indices)
          ? new Set(indices.map((n) => String(n)))
          : indices !== null && indices !== undefined
            ? new Set([String(indices)])
            : null;
      const targetSet = rawTargetSet ? new Set(rawTargetSet) : null;
      if (targetSet && prevTimeline.length) {
        // 합본(joinKoreanDubbingCues)의 앞·뒤 조각 중 하나가 수정되면 연결된 짝 인덱스만 함께 타겟에 포함 (전체 초기화 금지)
        for (const pSeg of prevTimeline) {
          if (!pSeg) continue;
          const pKey = String(pSeg.index ?? "");
          const conts = Array.isArray(pSeg.dubbingContinuationIndices)
            ? pSeg.dubbingContinuationIndices.map((x) => String(x))
            : pSeg.dubbingContinuationIndex != null
              ? [String(pSeg.dubbingContinuationIndex)]
              : [];
          if (conts.length && (targetSet.has(pKey) || conts.some((c) => targetSet.has(c)))) {
            if (pKey) targetSet.add(pKey);
            for (const c of conts) targetSet.add(c);
          }
        }
      }

      if (!targetSet) {
        pausedResume = null;
        stopActivePlayback(true);
        abortAllInflight();
        triggeredKeys.clear();
        dubTextOverrides.clear();
        condensedAttempted.clear();
        if (clearAudioCache) {
          bufferCache.clear();
          failedClips.clear();
        }
      } else {
        for (const cKey of Array.from(dubTextOverrides.keys())) {
          const prefix = String(cKey).split("|")[0];
          if (targetSet.has(prefix)) {
            dubTextOverrides.delete(cKey);
          }
        }
        for (const aKey of Array.from(condensedAttempted)) {
          const prefix = String(aKey).split("|")[0];
          if (targetSet.has(prefix)) {
            condensedAttempted.delete(aKey);
          }
        }
        if (pausedResume) {
          const resumePrefix = String(pausedResume.segKey || "").split(":")[0];
          if (targetSet.has(resumePrefix)) {
            pausedResume = null;
          }
        }
        const curVideo = getVideo();
        const curTimeNow = Number(curVideo?.currentTime || 0);
        const curOffset = Number(getSubtitleOffsetSec() || 0);
        const endByKey = new Map();
        for (const row of readSegments() || []) {
          if (row && row.index !== undefined && row.index !== null) {
            endByKey.set(String(row.index), Number(row.end_sec || 0) + curOffset);
          }
        }
        for (const tKey of Array.from(triggeredKeys)) {
          const prefix = String(tKey).split(":")[0];
          if (!targetSet.has(prefix)) continue;
          // 이미 재생이 끝난 과거 대사는 무효화 시에도 재발화하지 않음 (현재·미래 대사만 재합성 허용)
          const rowEnd = endByKey.get(prefix);
          if (rowEnd !== undefined && rowEnd <= curTimeNow - 0.15 && String(activeSegKey).split(":")[0] !== prefix) {
            continue;
          }
          triggeredKeys.delete(tKey);
        }
        for (let i = pendingQueue.length - 1; i >= 0; i -= 1) {
          const item = pendingQueue[i];
          const prefix = String(item?.segKey || "").split(":")[0];
          if (targetSet.has(prefix)) {
            pendingQueue.splice(i, 1);
          }
        }
        if (activeSegKey) {
          const activePrefix = String(activeSegKey).split(":")[0];
          if (targetSet.has(activePrefix)) {
            stopActivePlayback(false);
          }
        }
        if (clearAudioCache) {
          // 수정된 세그먼트의 이전 클립 키가 잔존하지 않도록 해당 문장/화자 관련 프리페치·실패 캐시 정리
          const segments = getSegments();
          const affectedKeys = new Set();
          for (const seg of segments) {
            if (!targetSet.has(String(seg?.index))) continue;
            const normTxt = normalizeSegmentText(seg?.translated_text || seg?.source_text || "");
            if (normTxt) affectedKeys.add(normTxt);
          }
          for (const [cKey, ctrl] of Array.from(inflight.entries())) {
            try { ctrl.abort(); } catch (_) {}
            inflight.delete(cKey);
          }
          if (engine === "qwen3_clone") {
            bufferCache.clear();
            failedClips.clear();
          } else {
            for (const cKey of Array.from(bufferCache.keys())) {
              const tail = String(cKey).split("|").slice(5).join("|");
              if (!affectedKeys.size || affectedKeys.has(tail)) {
                bufferCache.delete(cKey);
              }
            }
            for (const fKey of Array.from(failedClips.keys())) {
              failedClips.delete(fKey);
            }
          }
        }
      }
      if (enabled) {
        const v = getVideo();
        refreshPrefetch(v ? Number(v.currentTime || 0) : 0);
        tick();
      }
    }

    function assessFirstDubReadiness(targetTimeSec = null, sessionStatus = "running", targetSegIndex = null) {
      if (!enabled) {
        return { ready: true, reason: "dubbing_disabled", targetIndex: -1 };
      }
      const video = getVideo();
      const t =
        targetTimeSec !== null && targetTimeSec !== undefined && Number.isFinite(Number(targetTimeSec))
          ? Number(targetTimeSec)
          : Math.max(0, Number(video?.currentTime || 0));
      const segments = getSegments();
      const offsetSec = Number(getSubtitleOffsetSec() || 0);
      const hasClip = (seg, idx, text) => {
        const cap = computeSlotMaxDuration(segments, idx, offsetSec);
        const segVoice = resolveScopedVoice(seg);
        const segLang = normalizeTtsLang(seg?.target_lang || lang);
        const clipKey = buildClipKey(seg, segVoice, speed, cap, engine, segLang, text);
        if (bufferCache.has(clipKey)) return true;
        const effText = resolveEffectiveTtsText(segments, idx, offsetSec);
        if (effText && effText !== text) {
          const effClipKey = buildClipKey(seg, segVoice, speed, cap, engine, segLang, effText);
          if (bufferCache.has(effClipKey)) return true;
        }
        return false;
      };
      const effSegIndex =
        targetSegIndex !== null && targetSegIndex !== undefined && Number.isFinite(Number(targetSegIndex))
          ? Number(targetSegIndex)
          : (recentSeekPin && Date.now() - recentSeekPin.atMs <= 4500 ? recentSeekPin.targetSegIndex : null);
      if (effSegIndex != null) {
        const explicitIdx = segments.findIndex((s) => s && s.index === effSegIndex);
        if (explicitIdx >= 0) {
          const explicitSeg = segments[explicitIdx];
          const explicitText = resolveSegmentTtsText(segments, explicitIdx, offsetSec);
          if (!explicitText) {
            return { ready: true, reason: "empty_target_cue", targetIndex: explicitIdx };
          }
          return hasClip(explicitSeg, explicitIdx, explicitText)
            ? { ready: true, reason: "first_dub_ready", targetIndex: explicitIdx }
            : { ready: false, reason: "awaiting_first_dub", targetIndex: explicitIdx };
        }
      }
      return assessInitialDubReadiness(
        segments,
        hasClip,
        t,
        offsetSec,
        sessionStatus
      );
    }

    return {
      tick,
      handleSeek,
      refreshPrefetch,
      setEnabled,
      updateConfig,
      resetMedia,
      syncMediaRouting: () => applyGainTargets(false),
      setStemOutput,
      preparePlaybackAudio: () => {
        const ctx = ensureAudioGraph(true);
        if (ctx?.state === "suspended") void ctx.resume().catch(() => {});
        return () => !ctx || ctx.state === "running";
      },
      playTestSample,
      setSpeakerOverride,
      clearSpeakerOverrides,
      invalidateSegments,
      getSpeakingSegmentIndex,
      getSpeakingSegment,
      assessFirstDubReadiness,
      getTelemetry,
      isEnabled: () => enabled,
      getState: () => ({
        enabled,
        engine,
        voiceId,
        speed,
        duckLevel,
        ttsVolume,
        ducked,
        statusMessage,
        lastErrorMessage,
        queuedCount: pendingQueue.length,
        speakingIndex: getSpeakingSegmentIndex(),
      }),
    };
  }

  const api = {
    getSegmentSyncStart,
    joinKoreanDubbingCues,
    planDubbingTimeline,
    estimateSegmentSpeechSec,
    applyOverflowSlackBorrowing,
    MAX_PITCH_SAFE_MULTIPLIER,
    normalizeSegmentText,
    resolveSegmentTtsText,
    computeSlotMaxDuration,
    computePlaybackSlotEnd,
    computeTtsContiguousReadyUntil,
    assessInitialDubReadiness,
    resolveEngineClosedLoopProfile,
    computeClosedLoopRequiredSlackSec,
    evaluateClosedLoopResynthAdoption,
    resolveMinimalDubHudState,
    findActiveSegmentIndex,
    selectPrefetchIndices,
    buildClipKey,
    resolveSegmentVoiceId,
    genderMarkForVoice,
    createTtsDubber,
  };
  root.SubstreamTtsDubber = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(globalThis);
