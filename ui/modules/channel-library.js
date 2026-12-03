(() => {
  const profile = document.getElementById("liveMediaMetaAvatar");
  if (!profile) return;

  const storageKey = "snapplayer.channel-library.v1";
  const maxAge = 30 * 60 * 1000;
  const cacheFormat = 2;
  const manualCooldown = 60 * 1000;
  const retryCooldown = 10 * 60 * 1000;
  const maxSubscriptionFeedChannels = 50;
  const maxCacheEntries = 300;
  const attempted = new Map();
  const pending = new Map();
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(storageKey)) || {}; } catch {}
  const favorites = new Map(Object.entries(saved.favorites || {}));
  const savedVideos = new Map(Object.entries(saved.videos || {}));
  const groups = new Map(Object.entries(saved.groups || {}));
  const cache = new Map(Object.entries(saved.cache || {}));
  let persistedOauthConnected = Boolean(saved.oauthConnected);
  let persistedHomeLoggedIn = Boolean(saved.homeLoggedIn);
  function persist() {
    try {
      localStorage.setItem(storageKey, JSON.stringify({
        favorites: Object.fromEntries(favorites),
        videos: Object.fromEntries(savedVideos),
        groups: Object.fromEntries(groups),
        cache: Object.fromEntries([...cache].filter(([, entry]) => !entry.private)),
        oauthConnected: persistedOauthConnected,
        homeLoggedIn: persistedHomeLoggedIn,
      }));
    } catch {}
  }

  function currentChannel() {
    const meta = state.liveMediaMeta;
    if (!meta?.uploader || !isYouTubeUrl(state.liveVideoPath)) return null;
    for (const address of [meta.channel_url, meta.uploader_url]) {
      try {
        const url = new URL(address);
        if (!["www.youtube.com", "youtube.com", "m.youtube.com"].includes(url.hostname) ||
            !["https:", "http:"].includes(url.protocol)) continue;
        const path = decodeURIComponent(url.pathname);
        const key = path.match(/^\/((?:channel\/UC[A-Za-z0-9_-]{22})|(?:@|user\/|c\/)[\p{L}\p{N}_.-]{1,100})(?:\/|$)/u)?.[1];
        if (key) return { key, name: meta.uploader, avatar: meta.channel_avatar || meta.uploader_avatar };
      } catch {}
    }
    return { name: meta.uploader, avatar: meta.channel_avatar || meta.uploader_avatar };
  }

  const tr = (key, fallback, vars = null) => {
    if (window.SnapI18n?.tr) return window.SnapI18n.tr(key, fallback, vars);
    if (!vars) return fallback;
    let out = fallback;
    for (const [k, v] of Object.entries(vars)) out = out.replaceAll(`{${k}}`, String(v ?? ""));
    return out;
  };
  const preferredYoutubeLang = () => window.SnapI18n?.getPreferredYoutubeTitleLang?.() || "";

  const menu = document.createElement("div");
  menu.id = "channelProfileMenu";
  menu.setAttribute("popover", "auto");
  menu.setAttribute("aria-label", tr("channel.menuAria", "채널 메뉴"));
  menu.setAttribute("data-i18n-aria-label", "channel.menuAria");
  document.body.append(menu);
  const dialog = document.createElement("dialog");
  dialog.className = "channel-library";
  dialog.setAttribute("aria-labelledby", "channelLibraryTitle");
  dialog.innerHTML = `
    <header class="youtube-explore-header">
    <h2 id="channelLibraryTitle"><i class="youtube-play-mark" aria-hidden="true"></i><span data-i18n="yt.explore.title">YouTube 탐색</span></h2>
    <form class="youtube-search-form" role="search">
      <input type="search" aria-label="YouTube 검색어" data-i18n-aria-label="yt.explore.searchAria" placeholder="영상 검색" data-i18n-placeholder="yt.explore.searchPlaceholder" maxlength="150" required>
      <button type="submit" aria-label="검색" data-i18n="yt.explore.searchBtn" data-i18n-aria-label="yt.explore.searchBtn">검색</button>
    </form>
    <button type="button" data-close aria-label="닫기" data-i18n-aria-label="settings.closeAria">×</button>
    </header>
    <nav class="channel-library-tabs youtube-explore-tabs" aria-label="탐색 보기" data-i18n-aria-label="yt.explore.viewTabsAria">
      <button type="button" data-view="home" data-i18n="yt.explore.tab.home">홈</button>
      <button type="button" data-view="favorites" data-i18n="yt.explore.tab.favorites">즐겨찾기</button>
      <button type="button" data-view="subscriptions" data-i18n="yt.explore.tab.subscriptions">내 구독</button>
      <button type="button" data-view="recent" data-i18n="yt.explore.tab.recent">최근 재생</button>
      <button type="button" data-view="search" data-i18n="yt.explore.tab.search">검색 결과</button>
    </nav>
    <div class="youtube-explore-context">
    <div class="youtube-home-tools" hidden>
      <div class="youtube-home-nav">
        <button type="button" data-home-action="back" title="뒤로" data-i18n-title="yt.explore.homeBackTitle" disabled>◀</button>
        <button type="button" data-home-action="forward" title="앞으로" data-i18n-title="yt.explore.homeForwardTitle" disabled>▶</button>
        <button type="button" data-home-action="reload" title="새로고침" data-i18n-title="yt.explore.homeReloadTitle">↻</button>
        <button type="button" data-home-action="home" data-i18n="yt.explore.homeRootBtn">YouTube 홈</button>
        <button type="button" data-home-action="subscriptions" data-i18n="yt.explore.homeSubsBtn">구독 피드</button>
      </div>
      <span class="youtube-home-url" data-home-url>https://www.youtube.com/</span>
      <span class="youtube-home-tip" data-i18n="yt.explore.homeClickPlayTip">영상 클릭 시 SnapPlayer로 바로 재생</span>
      <button type="button" data-home-action="open_external" title="외부 브라우저에서 열기" data-i18n="yt.explore.homeOpenExternal" data-i18n-title="yt.explore.homeOpenExternalTitle">외부 창 ↗</button>
    </div>
    <div class="favorite-library-tools" hidden>
      <div class="channel-library-tabs" aria-label="즐겨찾기 종류" data-i18n-aria-label="yt.explore.favShelfAria">
        <button type="button" data-shelf="videos" data-i18n="yt.explore.shelfVideos">저장한 영상</button>
        <button type="button" data-shelf="channels" data-i18n="yt.explore.shelfChannels">저장한 채널</button>
        <button type="button" data-shelf="feed" data-i18n="yt.explore.shelfFeed">채널 새 영상</button>
      </div>
      <select data-favorite-group aria-label="즐겨찾기 그룹" data-i18n-aria-label="yt.explore.favGroupAria"></select>
      <input data-favorite-filter type="search" aria-label="저장 목록 검색" data-i18n-aria-label="yt.explore.favFilterPlaceholder" placeholder="저장 목록 검색" data-i18n-placeholder="yt.explore.favFilterPlaceholder">
      <button type="button" data-manage-groups data-i18n="yt.explore.manageGroupsBtn">그룹 관리</button>
    </div>
    <section class="youtube-account-tools" aria-label="YouTube 계정 연결" data-i18n-aria-label="yt.explore.accountSectionAria" hidden>
      <div class="youtube-account-intro">
        <i class="youtube-play-mark" aria-hidden="true"></i>
        <h3 data-account-title data-i18n="yt.explore.accountTitle">YouTube 구독 채널 가져오기</h3>
        <p data-account-message role="status"></p>
        <div class="youtube-account-actions">
          <button type="button" data-account-connect hidden data-i18n="yt.explore.accountConnect">Google 계정으로 연결</button>
          <button type="button" data-account-retry hidden data-i18n="yt.explore.accountRetry">연결 상태 다시 확인</button>
          <a data-account-home href="https://www.youtube.com/feed/subscriptions" target="_blank" rel="noopener noreferrer" data-i18n="yt.explore.accountOpenBrowser">브라우저에서 내 구독 열기 ↗</a>
        </div>
      </div>
      <button type="button" data-account-disconnect hidden data-i18n="yt.explore.accountDisconnect">연결 해제</button>
      <button type="button" data-account-sync hidden data-i18n="yt.explore.accountSync">구독 목록 갱신</button>
      <button type="button" data-account-more hidden data-i18n="yt.explore.accountMore">구독 채널 더 보기</button>
      <button type="button" data-account-favorite hidden data-i18n="yt.explore.accountAddFav">즐겨찾기에 추가</button>
    </section>
    <div class="channel-library-tools">
      <select data-channel-select aria-label="채널 선택" data-i18n-aria-label="yt.explore.channelSelectAria"></select>
      <div class="channel-library-tabs" aria-label="영상 종류" data-i18n-aria-label="yt.explore.videoTypeAria">
        <button type="button" data-tab="all" data-i18n="yt.explore.filter.all">전체</button>
        <button type="button" data-tab="videos" data-i18n="yt.explore.filter.videos">영상</button>
        <button type="button" data-tab="shorts" data-i18n="yt.explore.filter.shorts">쇼츠</button>
      </div>
      <select data-sort aria-label="업로드 순서" data-i18n-aria-label="yt.explore.sortAria">
        <option value="newest" data-i18n="yt.explore.sort.newest">최신순</option>
        <option value="oldest" data-i18n="yt.explore.sort.oldest">오래된순</option>
      </select>
      <button type="button" data-refresh data-i18n="yt.explore.refresh">수동 조회</button>
    </div>
    <div class="youtube-search-tools" hidden>
      <select data-search-sort aria-label="검색 결과 정렬" data-i18n-aria-label="yt.explore.searchSortAria"><option value="relevance" data-i18n="yt.explore.searchSortRelevance">관련도순</option><option value="latest" data-i18n="yt.explore.sort.newest">최신순</option></select>
      <select data-search-length aria-label="영상 길이" data-i18n-aria-label="yt.explore.searchLengthAria"><option value="all" data-i18n="yt.explore.searchLenAll">모든 길이</option><option value="short" data-i18n="yt.explore.searchLenShort">4분 미만</option><option value="long" data-i18n="yt.explore.searchLenLong">20분 이상</option></select>
      <label title="최근 재생 기록에서 저장 상태를 확인한 영상만 표시" data-i18n-title="yt.explore.searchSavedTitle"><input type="checkbox" data-search-saved> <span data-i18n="yt.explore.searchSavedLabel">저장된 자막만</span></label>
    </div>
    </div>
    <p class="channel-library-status" role="status"></p>
    <div class="youtube-home-stage" hidden>
      <div class="youtube-home-fallback">
        <p data-home-fallback-msg data-i18n="yt.explore.homeLoadingMsg">YouTube 홈 화면을 불러오는 중...</p>
        <div class="youtube-home-fallback-actions">
          <button type="button" data-home-action="open_external" data-i18n="yt.explore.homeOpenBrowserBtn">새 탭에서 YouTube 열기 ↗</button>
        </div>
      </div>
    </div>
    <div class="channel-library-grid"></div>
    <div class="youtube-search-footer" hidden><button type="button" data-more data-i18n="yt.explore.loadMore">더 보기</button></div>`;
  document.body.append(dialog);
  const select = dialog.querySelector("[data-channel-select]");
  const sort = dialog.querySelector("[data-sort]");
  const refresh = dialog.querySelector("[data-refresh]");
  const status = dialog.querySelector(".channel-library-status");
  const grid = dialog.querySelector(".channel-library-grid");
  const favoritesTools = dialog.querySelector(".channel-library-tools");
  const shelfTools = dialog.querySelector(".favorite-library-tools");
  const groupSelect = dialog.querySelector("[data-favorite-group]");
  const shelfFilter = dialog.querySelector("[data-favorite-filter]");
  let shelf = savedVideos.size || !favorites.size ? "videos" : "feed";
  let groupFilter = "";
  const searchTools = dialog.querySelector(".youtube-search-tools");
  const homeTools = dialog.querySelector(".youtube-home-tools");
  const homeStage = dialog.querySelector(".youtube-home-stage");
  const homeUrlEl = homeTools?.querySelector("[data-home-url]") || null;
  const homeTipEl = homeTools?.querySelector(".youtube-home-tip") || null;
  const homeFallback = homeStage?.querySelector(".youtube-home-fallback") || null;
  const homeFallbackMsg = homeStage?.querySelector("[data-home-fallback-msg]") || null;
  const form = dialog.querySelector("form");
  const searchInput = form.querySelector("input");
  const searchSubmit = form.querySelector("button");
  const more = dialog.querySelector("[data-more]");
  const homeBrowser = {
    ready: false,
    url: "https://www.youtube.com/",
    title: "YouTube",
    canGoBack: false,
    canGoForward: false,
    loggedIn: persistedHomeLoggedIn,
    error: "",
  };
  let hasOpenedExplore = false;
  let autoHomeSwitchCanceled = false;
  let view = (favorites.size || savedVideos.size) ? "favorites" : "recent";
  const scrollPositions = new Map();
  const searchCache = new Map();
  let search = { query: "", page: 0, entries: [], hasMore: false, error: "", loading: false };
  let recentCheckedAt = 0;
  const accountTools = dialog.querySelector(".youtube-account-tools");
  const account = {
    connected: false, configured: false, pending: false, message: "", busy: false,
    checked: false, checking: false, statusError: false,
    channels: new Map(), cursor: "", selected: "", loaded: false, timer: null, generation: 0,
  };
  let selected = "";
  let tab = "all";
  let preview = null;
  let busy = false;
  let message = "";

  function isDesktopHomeSupported() {
    return Boolean(typeof window !== "undefined" && typeof window.pywebview?.api?.sync_youtube_home_browser === "function");
  }

  function hasYoutubeAccountSession() {
    return Boolean(account.connected || homeBrowser.loggedIn || persistedOauthConnected || persistedHomeLoggedIn);
  }

  function hasOverlappingModal() {
    if (typeof document === "undefined" || typeof document.getElementById !== "function") return false;
    for (const modalId of [
      "settingsModal",
      "modelManagerModal",
      "vocabularyModal",
      "reprocessModal",
      "savedVideosModal",
      "lexiconModal",
      "appDialogModal",
      "appShutdownOverlay",
    ]) {
      const node = document.getElementById(modalId);
      if (node && !node.classList?.contains?.("hidden")) return true;
    }
    return false;
  }

  function applyHomeStatePayload(nextState) {
    if (!nextState || typeof nextState !== "object") return;
    if ("ready" in nextState) homeBrowser.ready = Boolean(nextState.ready);
    if (nextState.url) homeBrowser.url = String(nextState.url);
    if (nextState.title) homeBrowser.title = String(nextState.title);
    if ("canGoBack" in nextState) homeBrowser.canGoBack = Boolean(nextState.canGoBack);
    if ("canGoForward" in nextState) homeBrowser.canGoForward = Boolean(nextState.canGoForward);
    if ("loggedIn" in nextState) {
      homeBrowser.loggedIn = Boolean(nextState.loggedIn);
      if (homeBrowser.loggedIn !== persistedHomeLoggedIn) {
        persistedHomeLoggedIn = homeBrowser.loggedIn;
        persist();
      }
    }
    if ("error" in nextState) homeBrowser.error = String(nextState.error || "");
  }

  function renderHomeBrowser() {
    if (homeUrlEl) {
      homeUrlEl.textContent = homeBrowser.url || "https://www.youtube.com/";
      homeUrlEl.title = homeBrowser.title ? `${homeBrowser.title}\n${homeBrowser.url}` : homeBrowser.url;
    }
    if (homeTipEl) {
      const curUrl = String(homeBrowser.url || "");
      const isAuthFlow = /accounts\.(google|youtube)\./i.test(curUrl);
      homeTipEl.textContent = isAuthFlow
        ? tr("yt.explore.homeAuthTip", "패스키 오류 없이 비밀번호·2단계 인증으로 로그인하세요")
        : !homeBrowser.loggedIn
        ? tr("yt.explore.homeLoginHint", "내장 브라우저에 한 번 로그인하면 계정이 유지됩니다 (구독 연동과 별개)")
        : tr("yt.explore.homeClickPlayTip", "영상 클릭 시 SnapPlayer로 바로 재생");
    }
    if (homeTools) {
      const backBtn = homeTools.querySelector('[data-home-action="back"]');
      const fwdBtn = homeTools.querySelector('[data-home-action="forward"]');
      if (backBtn) backBtn.disabled = !isDesktopHomeSupported() || !homeBrowser.canGoBack;
      if (fwdBtn) fwdBtn.disabled = !isDesktopHomeSupported() || !homeBrowser.canGoForward;
    }
    if (homeFallback) {
      const hideFallback = isDesktopHomeSupported() && homeBrowser.ready && !homeBrowser.error;
      homeFallback.hidden = hideFallback;
    }
    if (homeFallbackMsg) {
      homeFallbackMsg.textContent = !isDesktopHomeSupported()
        ? tr("yt.explore.homeDesktopOnlyMsg", "실제 YouTube 홈 화면 임베드는 SnapPlayer 데스크톱 앱 창에서 지원됩니다. 아래 버튼으로 브라우저에서 열거나 다른 탭을 이용해 보세요.")
        : homeBrowser.error
        ? tr("yt.explore.homeErrorMsg", "YouTube 홈 화면을 불러오지 못했습니다: {err}", { err: homeBrowser.error })
        : tr("yt.explore.homeLoadingMsg", "YouTube 홈 화면을 불러오는 중...");
    }
  }

  function syncYoutubeHomeBrowser(forceVisible = null) {
    const wantVisible = forceVisible === null
      ? Boolean(dialog.open && view === "home" && !document.hidden && !hasOverlappingModal())
      : Boolean(forceVisible);
    if (!isDesktopHomeSupported()) return;
    let payload = { visible: false };
    if (wantVisible && homeStage && typeof homeStage.getBoundingClientRect === "function") {
      const rect = homeStage.getBoundingClientRect();
      if (rect && rect.width >= 48 && rect.height >= 48) {
        payload = {
          visible: true,
          x: rect.left,
          y: rect.top,
          width: rect.width,
          height: rect.height,
          viewportWidth: window.innerWidth || 1280,
          viewportHeight: window.innerHeight || 800,
        };
      }
    }
    try {
      const ret = window.pywebview.api.sync_youtube_home_browser(payload);
      if (ret && typeof ret.then === "function") {
        void ret.then((st) => {
          applyHomeStatePayload(st);
          if (view === "home") renderHomeBrowser();
        }).catch(() => {});
      }
    } catch {}
  }

  function runYoutubeHomeCommand(action, url = "") {
    if (action === "open_external" && !isDesktopHomeSupported()) {
      window.open(url || homeBrowser.url || "https://www.youtube.com/", "_blank", "noopener,noreferrer");
      return;
    }
    if (!isDesktopHomeSupported()) return;
    try {
      const ret = window.pywebview.api.youtube_home_command(action, url);
      if (ret && typeof ret.then === "function") {
        void ret.then((st) => {
          applyHomeStatePayload(st);
          if (view === "home") renderHomeBrowser();
        }).catch(() => {});
      }
    } catch {}
  }

  window.__snapUpdateYoutubeHomeState = (nextState) => {
    applyHomeStatePayload(nextState);
    if (view === "home") renderHomeBrowser();
  };

  window.__snapHandleEmbeddedYoutubeVideo = (videoUrl) => {
    const clean = String(videoUrl || "").trim();
    if (!clean) return;
    closeExplorer();
    void loadAndStartLiveVideo(clean);
  };

  function closeExplorer() {
    scrollPositions.set(view, grid.scrollTop);
    syncYoutubeHomeBrowser(false);
    dialog.close();
  }

  function button(label, action) {
    const node = document.createElement("button");
    node.type = "button";
    node.textContent = label;
    node.onclick = action;
    return node;
  }

  function avatar(channel) {
    const node = document.createElement("span");
    node.className = "channel-library-avatar";
    node.textContent = Array.from(channel.name)[0] || "";
    const src = sanitizeExternalHttpUrl(channel.avatar);
    if (src) {
      const image = new Image();
      image.alt = "";
      image.referrerPolicy = "no-referrer";
      image.loading = "lazy";
      image.onerror = () => image.remove();
      image.src = src;
      node.append(image);
    }
    return node;
  }

  function visibleChannels() {
    if (view === "subscriptions") {
      if (!account.connected) return [];
      const selectedChannel = account.channels.get(account.selected);
      return selectedChannel ? [selectedChannel] : [...account.channels.values()].slice(0, maxSubscriptionFeedChannels);
    }
    if (!selected) return grouped(favorites);
    const channel = favorites.get(selected) || (preview?.key === selected ? preview : null);
    return channel ? [channel] : [];
  }

  function grouped(collection) {
    return [...collection.values()].filter(item => !groupFilter ||
      (groupFilter === "ungrouped" ? !(item.groups || []).some(id => groups.has(id)) : (item.groups || []).includes(groupFilter)));
  }

  function matchShelf(item) {
    const query = shelfFilter.value.trim().toLocaleLowerCase();
    return !query || [item.name, item.title, item.channel?.name].some(value => value?.toLocaleLowerCase().includes(query));
  }

  function renderGroups() {
    groupSelect.replaceChildren(
      new Option(tr("yt.explore.allGroups", "모든 그룹"), ""),
      new Option(tr("yt.explore.ungrouped", "그룹 미지정"), "ungrouped")
    );
    for (const [key, name] of groups) groupSelect.add(new Option(name, key));
    groupSelect.value = groupFilter;
    for (const control of shelfTools.querySelectorAll("[data-shelf]")) {
      control.setAttribute("aria-pressed", String(control.dataset.shelf === shelf));
    }
  }

  function favoriteEditor(title, build) {
    const editor = document.createElement("dialog");
    editor.className = "favorite-editor";
    editor.setAttribute("aria-labelledby", "favoriteEditorTitle");
    const heading = document.createElement("h2");
    heading.id = "favoriteEditorTitle";
    heading.textContent = title;
    editor.append(heading);
    const close = () => editor.close();
    editor.addEventListener("close", () => editor.remove(), { once: true });
    const body = document.createElement("div");
    body.className = "favorite-editor-body";
    editor.append(body);
    build(body, close);
    document.body.append(editor);
    editor.showModal();
  }

  function editorInput(label) {
    const input = document.createElement("input");
    input.type = "text";
    input.maxLength = 40;
    input.placeholder = label;
    input.setAttribute("aria-label", label);
    return input;
  }

  function validGroupName(input, editing = "") {
    const name = input.value.trim().replace(/\s+/g, " ");
    const duplicate = [...groups].some(([key, existing]) => key !== editing && existing.toLocaleLowerCase() === name.toLocaleLowerCase());
    input.setCustomValidity(
      !name
        ? tr("yt.explore.groupErrEmpty", "그룹 이름을 입력하세요.")
        : duplicate
        ? tr("yt.explore.groupErrDup", "이미 있는 그룹 이름입니다.")
        : ""
    );
    return input.reportValidity() ? name : "";
  }

  function newGroupId() {
    return "group-" + crypto.getRandomValues(new Uint32Array(4)).join("-");
  }

  function saveFavorite(kind, key, item) {
    const collection = kind === "channel" ? favorites : savedVideos;
    const existing = collection.get(key);
    const name = kind === "channel" ? item.name : item.title;
    favoriteEditor(
      existing ? tr("yt.explore.favEditTitle", "즐겨찾기 편집") : tr("yt.explore.favSaveTitle", "즐겨찾기에 저장"),
      (body, close) => {
      const title = document.createElement("p");
      title.className = "favorite-editor-item";
      title.textContent = name;
      const choices = document.createElement("div");
      choices.className = "favorite-editor-groups";
      const checked = new Set(existing?.groups || (dialog.open && view === "favorites" && groups.has(groupFilter) ? [groupFilter] : []));
      const updateGroups = () => {
        choices.replaceChildren();
        for (const [id, label] of groups) {
          const row = document.createElement("label");
          const input = document.createElement("input");
          input.type = "checkbox";
          input.checked = checked.has(id);
          input.onchange = () => input.checked ? checked.add(id) : checked.delete(id);
          row.append(input, label);
          choices.append(row);
        }
      };
      const create = document.createElement("form");
      create.className = "favorite-editor-row";
      const input = editorInput(tr("yt.explore.newGroupPh", "새 그룹 이름"));
      input.oninput = () => input.setCustomValidity("");
      const add = button(tr("yt.explore.createGroupBtn", "그룹 만들기"), () => {});
      add.type = "submit";
      create.append(input, add);
      create.onsubmit = event => {
        event.preventDefault();
        const groupName = validGroupName(input);
        if (!groupName) return;
        const id = newGroupId();
        groups.set(id, groupName);
        checked.add(id);
        input.value = "";
        persist();
        updateGroups();
        if (dialog.open) renderGroups();
      };
      const actions = document.createElement("div");
      actions.className = "favorite-editor-actions";
      if (existing) actions.append(button(tr("yt.explore.favRemoveBtn", "즐겨찾기에서 제거"), () => {
        collection.delete(key);
        if (kind === "channel") {
          for (const type of ["videos", "shorts"]) {
            const entry = cache.get(cacheKey(item, type));
            if (entry) entry.private = account.channels.has(key);
          }
          if (selected === key && preview?.key !== key) selected = "";
        }
        finishFavoriteEdit(close, tr("yt.explore.favRemovedToast", "즐겨찾기에서 제거했습니다."));
      }));
      const save = button(tr("vocab.saveBtn", "저장"), () => {
        collection.set(key, { ...(existing || {}), ...item, groups: [...checked].filter(id => groups.has(id)), savedAt: existing?.savedAt || Date.now() });
        if (kind === "channel") {
          for (const type of ["videos", "shorts"]) {
            const entry = cache.get(cacheKey(item, type));
            if (entry) entry.private = false;
          }
        }
        finishFavoriteEdit(close, tr("yt.explore.favSavedToast", "즐겨찾기에 저장했습니다."));
      });
      save.className = "favorite-editor-primary";
      actions.append(button(tr("common.cancel", "취소"), close), save);
      updateGroups();
      body.append(title, choices, create, actions);
    });
  }

  function finishFavoriteEdit(close, message) {
    persist();
    close();
    if (dialog.open) {
      updateChannelOptions();
      render();
    } else if (typeof showToast === "function") {
      showToast(message);
    }
  }

  function manageGroups() {
    favoriteEditor(
      tr("mod.chGroupsTitle", "즐겨찾기 그룹 관리"),
      (body, close) => {
      const row = document.createElement("form");
      row.className = "favorite-editor-row";
      const picker = document.createElement("select");
      picker.setAttribute("aria-label", tr("yt.explore.editGroupAria", "편집할 그룹"));
      const input = editorInput(tr("yt.explore.groupNamePh", "그룹 이름"));
      input.oninput = () => input.setCustomValidity("");
      const save = button(tr("yt.explore.groupCreateBtn", "만들기"), () => {});
      save.type = "submit";
      const remove = button(tr("yt.explore.groupDeleteBtn", "그룹 삭제"), () => {
        const id = picker.value;
        groups.delete(id);
        for (const collection of [favorites, savedVideos]) {
          for (const item of collection.values()) item.groups = (item.groups || []).filter(key => key !== id);
        }
        if (groupFilter === id) groupFilter = "";
        selected = "";
        finishFavoriteEdit(close, tr("yt.explore.groupDeletedToast", "그룹을 삭제했습니다."));
      });
      const help = document.createElement("p");
      help.textContent = tr("yt.explore.groupDeleteHelp", "그룹을 삭제해도 영상과 채널은 즐겨찾기에 남습니다.");
      const update = () => {
        input.setCustomValidity("");
        input.value = groups.get(picker.value) || "";
        save.textContent = picker.value ? tr("yt.explore.groupRenameBtn", "이름 저장") : tr("yt.explore.groupCreateBtn", "만들기");
        remove.hidden = !picker.value;
      };
      picker.add(new Option(tr("yt.explore.newGroupOption", "새 그룹"), ""));
      for (const [id, name] of groups) picker.add(new Option(name, id));
      if (groups.has(groupFilter)) picker.value = groupFilter;
      picker.onchange = update;
      row.onsubmit = event => {
        event.preventDefault();
        const name = validGroupName(input, picker.value);
        if (!name) return;
        groups.set(picker.value || newGroupId(), name);
        finishFavoriteEdit(close, tr("yt.explore.groupSavedToast", "그룹을 저장했습니다."));
      };
      const actions = document.createElement("div");
      actions.className = "favorite-editor-actions";
      actions.append(remove, button(tr("settings.closePlain", "닫기"), close));
      row.append(picker, input, save);
      body.append(row, help, actions);
      update();
    });
  }

  const tabs = () => tab === "all" ? ["videos", "shorts"] : [tab];
  const cacheKey = (channel, type) => channel.key + ":" + type;
  let _relTimeLang = "";
  let _relTimeFmt = null;
  function _getRelativeTimeFormatter() {
    const lang = window.SnapI18n?.getUiLang?.() || "ko";
    if (!_relTimeFmt || _relTimeLang !== lang) {
      _relTimeLang = lang;
      try {
        _relTimeFmt = new Intl.RelativeTimeFormat(lang, { numeric: "always" });
      } catch {
        _relTimeFmt = new Intl.RelativeTimeFormat("ko", { numeric: "always" });
      }
    }
    return _relTimeFmt;
  }

  function uploadTime(item) {
    const exact = Date.parse(item.published_at || "");
    if (Number.isFinite(exact)) return { milliseconds: exact, precision: "exact" };
    const estimate = Number(item.timestamp) * 1000;
    if (estimate > 0 && Number.isFinite(new Date(estimate).getTime())) {
      return { milliseconds: estimate, precision: "estimate" };
    }
    const date = String(item.upload_date || "").match(/^(\d{4})(\d{2})(\d{2})$/);
    const day = date ? Date.parse(`${date[1]}-${date[2]}-${date[3]}T00:00:00Z`) : NaN;
    return Number.isFinite(day) ? { milliseconds: day, precision: "day" } : null;
  }

  function formatUploadTime(upload, now = Date.now()) {
    const seconds = Math.max(0, (now - upload.milliseconds) / 1000);
    if (upload.precision === "day" && seconds < 86400) return tr("yt.explore.timeToday", "오늘");
    if (seconds < 60) return tr("yt.explore.timeJustNow", "방금 전");
    const units = [["year", 31536000], ["month", 2592000], ["day", 86400], ["hour", 3600], ["minute", 60]];
    const [unit, span] = units.find(([, size]) => seconds >= size);
    return _getRelativeTimeFormatter().format(-Math.floor(seconds / span), unit);
  }

  function favoriteItems() {
    const channels = visibleChannels();
    const entries = new Map();
    for (const channel of channels) {
      for (const type of tabs()) {
        for (const item of cache.get(cacheKey(channel, type))?.entries || []) {
          entries.set(item.id, { ...item, channel, type });
        }
      }
    }
    const ordered = [...entries.values()].map(item => ({ ...item, upload: uploadTime(item) }));
    const direction = sort.value === "oldest" ? 1 : -1;
    ordered.sort((a, b) => {
      if (!a.upload || !b.upload) return Number(Boolean(b.upload)) - Number(Boolean(a.upload));
      return direction * (a.upload.milliseconds - b.upload.milliseconds);
    });
    return ordered;
  }

  function recentItems() {
    return mergeRecentEntries().filter(item => item.is_youtube).flatMap(item => {
      const id = extractYouTubeVideoIdClient(item.video_path);
      return id ? [{
        ...item, id, type: item.is_shorts ? "shorts" : "videos",
        duration: item.duration_sec, channel: { name: item.uploader || "YouTube" },
        storedSubtitles: item.segment_count > 0,
      }] : [];
    });
  }

  function resultItems() {
    const saved = new Set(recentItems().filter(item => item.storedSubtitles).map(item => item.id));
    const length = dialog.querySelector("[data-search-length]").value;
    const savedOnly = dialog.querySelector("[data-search-saved]").checked;
    const items = search.entries
      .filter(item => !savedOnly || saved.has(item.id))
      .filter(item => length === "all" || (item.duration > 0 && (length === "short" ? item.duration < 240 : item.duration >= 1200)))
      .map(item => ({ ...item, upload: uploadTime(item), channel: { name: item.channel || item.uploader || "YouTube" }, storedSubtitles: saved.has(item.id) }));
    if (dialog.querySelector("[data-search-sort]").value === "latest") {
      items.sort((a, b) => (b.upload?.milliseconds ?? -Infinity) - (a.upload?.milliseconds ?? -Infinity));
    }
    return items;
  }

  function render() {
    const channels = visibleChannels();
    const isShelf = view === "favorites";
    const channelShelf = isShelf && shelf === "channels";
    const videoShelf = isShelf && shelf === "videos";
    const items = view === "search" ? resultItems() : view === "recent" ? recentItems() : channelShelf ? [] :
      videoShelf ? grouped(savedVideos).filter(matchShelf).sort((a, b) => b.savedAt - a.savedAt).map(item => ({ ...item, upload: uploadTime(item) })) : favoriteItems();
    const scrollTop = grid.scrollTop;
    const focusedId = grid.contains(document.activeElement) ? document.activeElement.dataset.videoId : null;
    grid.replaceChildren();
    if (channelShelf) {
      for (const channel of grouped(favorites).filter(matchShelf)) {
        const row = document.createElement("article");
        row.className = "favorite-channel-card";
        const open = button(channel.name, () => openLibrary(channel));
        open.prepend(avatar(channel));
        const edit = button(tr("yt.explore.editGroupsBtn", "그룹 편집"), () => saveFavorite("channel", channel.key, channel));
        row.append(open, edit);
        const labels = (channel.groups || []).map(id => groups.get(id)).filter(Boolean);
        if (labels.length) {
          const detail = document.createElement("small");
          detail.textContent = labels.join(" · ");
          row.append(detail);
        }
        grid.append(row);
      }
    }
    for (const item of items) {
      const card = button("", () => {
        closeExplorer();
        const path = item.type === "shorts" ? "shorts/" + item.id : "watch?v=" + item.id;
        void loadAndStartLiveVideo(item.video_path || "https://www.youtube.com/" + path);
      });
      const videoPath = item.video_path || "https://www.youtube.com/" + (item.type === "shorts" ? "shorts/" : "watch?v=") + item.id;
      const key = recentMediaKey(videoPath);
      card.dataset.videoId = key;
      card.classList.add("youtube-video-card");
      const artwork = document.createElement("span");
      artwork.className = "youtube-video-artwork";
      const thumb = new Image();
      thumb.alt = "";
      thumb.loading = "lazy";
      thumb.decoding = "async";
      thumb.referrerPolicy = "no-referrer";
      thumb.addEventListener("error", () => {
        artwork.classList.add("is-unavailable");
        thumb.hidden = true;
      });
      thumb.src = item.type === "local" ? "/api/media/recent-thumbnail?" + new URLSearchParams({ path: videoPath }) :
        "https://i.ytimg.com/vi/" + item.id + "/mqdefault.jpg";
      artwork.append(thumb);
      if (item.type === "shorts") {
        const kind = document.createElement("span");
        kind.className = "youtube-video-kind";
        kind.textContent = tr("yt.explore.filter.shorts", "쇼츠");
        artwork.append(kind);
      }
      if (item.duration > 0) {
        const duration = document.createElement("span");
        duration.className = "youtube-video-duration";
        duration.textContent = formatClock(item.duration);
        artwork.append(duration);
      }
      const title = document.createElement("strong");
      title.textContent = item.title || item.id;
      title.title = title.textContent;
      card.append(artwork, title);
      if (!(isShelf && shelf === "feed" && selected) && !(view === "subscriptions" && account.selected)) {
        const author = document.createElement("span");
        author.className = "channel-library-author";
        if (view === "favorites" || view === "subscriptions") author.append(avatar(item.channel));
        const channelName = document.createElement("span");
        channelName.textContent = item.channel.name;
        author.append(channelName);
        card.append(author);
      }
      const detail = document.createElement("small");
      detail.textContent = [
        item.view_count != null
          ? tr("yt.explore.viewsLabel", "조회수 {count}", {
              count: formatCompactViewCount(item.view_count) || tr("yt.explore.viewsZero", "0회"),
            })
          : "",
        item.playback_sec > 0
          ? tr("yt.explore.resumeFrom", "{clock}부터 이어보기", { clock: formatClock(item.playback_sec) })
          : "",
        item.storedSubtitles ? tr("yt.explore.subSavedTag", "SnapPlayer 자막 저장됨") : "",
      ].filter(Boolean).join(" · ");
      if (item.upload) {
        if (detail.textContent) detail.append(" · ");
        const time = document.createElement("time");
        const date = new Date(item.upload.milliseconds);
        time.dateTime = date.toISOString();
        time.dataset.precision = item.upload.precision;
        time.title = item.upload.precision === "exact"
          ? date.toLocaleString(window.SnapI18n?.getDateLocale?.() || "ko-KR")
          : item.upload.precision === "day"
          ? date.toISOString().slice(0, 10)
          : tr("yt.explore.approxTime", "YouTube 목록의 대략적인 시간");
        time.textContent = formatUploadTime(item.upload);
        detail.append(time);
      } else if (isShelf && shelf === "feed") {
        if (detail.textContent) detail.append(" · ");
        detail.append(tr("yt.explore.uploadUnknown", "업로드 시간 미공개"));
      }
      if (videoShelf) {
        const labels = (item.groups || []).map(id => groups.get(id)).filter(Boolean);
        if (labels.length) detail.append((detail.textContent ? " · " : "") + labels.join(" · "));
      }
      card.append(detail);
      const wrapper = document.createElement("article");
      wrapper.className = "youtube-video-tile";
      const isSaved = savedVideos.has(key);
      const save = button(isSaved ? "★" : "☆", () => saveFavorite("video", key, videoFavorite(item, videoPath)));
      save.className = "youtube-video-save";
      save.title = isSaved ? tr("yt.explore.favEditTitle", "즐겨찾기 편집") : tr("yt.explore.favVideoTitle", "영상 즐겨찾기에 저장");
      save.setAttribute("aria-label", save.title + ": " + (item.title || item.id));
      save.classList.toggle("is-saved", isSaved);
      wrapper.append(card, save);
      grid.append(wrapper);
    }
    if (focusedId) [...grid.querySelectorAll("[data-video-id]")].find(card => card.dataset.videoId === focusedId)?.focus({ preventScroll: true });
    grid.scrollTop = scrollTop;
    for (const control of dialog.querySelectorAll("[data-tab]")) {
      control.setAttribute("aria-pressed", String(control.dataset.tab === tab));
    }
    const isHome = view === "home";
    grid.hidden = isHome;
    if (homeTools) homeTools.hidden = !isHome;
    if (homeStage) homeStage.hidden = !isHome;
    if (isHome) {
      renderHomeBrowser();
      requestAnimationFrame(() => syncYoutubeHomeBrowser());
    } else {
      syncYoutubeHomeBrowser(false);
    }
    refresh.disabled = busy || !channels.length;
    shelfTools.hidden = !isShelf;
    shelfFilter.hidden = shelf === "feed";
    if (isShelf) renderGroups();
    favoritesTools.hidden = !(isShelf && shelf === "feed") && !(view === "subscriptions" && account.connected && account.channels.size);
    accountTools.hidden = view !== "subscriptions";
    if (view === "subscriptions") renderAccount();
    searchTools.hidden = view !== "search";
    more.parentElement.hidden = view !== "search" || !search.hasMore;
    more.disabled = search.loading;
    searchSubmit.disabled = search.loading;
    for (const control of dialog.querySelectorAll("[data-view]")) {
      control.setAttribute("aria-pressed", String(control.dataset.view === view));
    }
    status.textContent = isHome ? "" :
      (videoShelf || channelShelf) && !grid.children.length && shelfFilter.value.trim() ? tr("yt.explore.statusNoSavedMatch", "검색 조건에 맞는 저장 항목이 없습니다.") :
      channelShelf ? (grid.children.length ? tr("yt.explore.statusChannelsCount", "채널 {count}개", { count: grid.children.length }) : tr("yt.explore.statusNoChannels", "저장한 채널이 없습니다.")) :
      videoShelf ? (items.length ? tr("yt.explore.statusVideosCount", "영상 {count}개", { count: items.length }) : groupFilter ? tr("yt.explore.statusNoGroupVideos", "이 그룹에 저장된 영상이 없습니다.") : tr("yt.explore.statusNoSavedVideos", "영상 카드의 별을 눌러 저장하세요. 재생 중에는 더보기에서 저장할 수 있습니다.")) :
      view === "search" ? search.error || (search.loading ? tr("yt.explore.statusSearching", "YouTube 검색 중…") :
      search.query ? items.length ? tr("yt.explore.statusSearchCount", "‘{query}’ · 영상 {count}개", { query: search.query, count: items.length }) :
        search.entries.length ? tr("yt.explore.statusNoFilteredMatch", "필터에 맞는 영상이 없습니다. 필터를 바꾸거나 더 보기를 눌러보세요.") : tr("yt.explore.statusNoResults", "검색 결과가 없습니다.") :
      tr("yt.explore.statusEnterQuery", "검색어를 입력하고 Enter를 누르세요.")) : view === "recent" ?
      items.length ? tr("yt.explore.statusRecentCount", "최근 YouTube 영상 {count}개", { count: items.length }) : tr("yt.explore.statusNoRecent", "최근 재생한 YouTube 영상이 없습니다.") :
      view === "subscriptions" && !account.channels.size ? "" : message || (items.length ? tr("yt.explore.statusVideosCount", "영상 {count}개", { count: items.length }) :
      channels.length ? tr("yt.explore.statusPressRefresh", "저장된 영상이 없습니다. 수동 조회를 눌러 확인하세요.") : tr("yt.explore.statusAddFromPlayer", "영상 하단의 채널 프로필에서 즐겨찾기를 추가하세요."));
  }

  function videoFavorite(item, path) {
    return {
      id: item.id, video_path: path, title: item.title || item.id, type: item.type || "videos",
      duration: item.duration, view_count: item.view_count, timestamp: item.timestamp,
      upload_date: item.upload_date, published_at: item.published_at,
      channel: { name: item.channel?.name || "YouTube", avatar: item.channel?.avatar || "" },
    };
  }

  function setCacheEntry(key, value) {
    cache.set(key, value);
    while (cache.size > maxCacheEntries) {
      const evictKey = [...cache].find(([, entry]) => entry.private)?.[0] ?? cache.keys().next().value;
      cache.delete(evictKey);
    }
  }

  async function lookupSubscriptions(channels = visibleChannels(), manual = false) {
    const now = Date.now();
    const preferredLang = preferredYoutubeLang();
    const targets = channels.filter(channel => ["videos", "shorts"].some(type => {
      const key = cacheKey(channel, type);
      const previous = cache.get(key);
      const langChanged = Boolean(previous && (previous.preferredLang ?? "") !== preferredLang);
      if (!langChanged && now - (attempted.get(key) ?? 0) < (manual ? manualCooldown : retryCooldown)) return false;
      return manual || langChanged || previous?.format !== cacheFormat || now - previous.at >= maxAge;
    }));
    if (busy || !targets.length) {
      if (manual && !busy) {
        message = tr("yt.explore.cooldown", "최근 조회한 목록입니다. 1분 간격으로 다시 조회할 수 있어요.");
        render();
      }
      return;
    }
    busy = true;
    message = tr("yt.explore.subLoading", `구독 채널 ${targets.length}개 한 번에 조회 중…`, { count: targets.length });
    render();
    const stamp = Date.now();
    for (const channel of targets) {
      attempted.set(cacheKey(channel, "videos"), stamp);
      attempted.set(cacheKey(channel, "shorts"), stamp);
    }
    let authExpired = false;
    try {
      const response = await fetch("/api/youtube-account/subscription-feed", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          channel_ids: targets.map(channel => channel.key),
          refresh: manual,
          preferred_lang: preferredLang,
        }),
        signal: AbortSignal.timeout(25000),
      });
      if (response.status === 401) {
        authExpired = true;
        account.connected = false;
        clearSubscriptions();
        account.message = tr("yt.explore.subExpired", "YouTube 연결 권한이 만료되었습니다. 다시 연결해 주세요.");
        message = "";
        return;
      }
      if (!response.ok) throw new Error("Subscription feed failed");
      const data = await response.json();
      if (!Array.isArray(data.entries)) throw new Error("Invalid response");
      if (!account.connected) return;
      const groupedByChannel = new Map();
      for (const entry of data.entries) {
        if (!entry?.channel_key) continue;
        let bucket = groupedByChannel.get(entry.channel_key);
        if (!bucket) {
          bucket = { videos: [], shorts: [] };
          groupedByChannel.set(entry.channel_key, bucket);
        }
        if (entry.type === "shorts") bucket.shorts.push(entry);
        else bucket.videos.push(entry);
      }
      const failedKeys = new Set(Array.isArray(data.failed_channel_keys) ? data.failed_channel_keys : []);
      const fetchedAt = Date.now();
      for (const channel of targets) {
        if (!account.channels.has(channel.key) || failedKeys.has(channel.key)) continue;
        const bucket = groupedByChannel.get(channel.key) || { videos: [], shorts: [] };
        const isPrivate = !favorites.has(channel.key);
        setCacheEntry(cacheKey(channel, "videos"), { at: fetchedAt, format: cacheFormat, entries: bucket.videos, private: isPrivate, preferredLang });
        setCacheEntry(cacheKey(channel, "shorts"), { at: fetchedAt, format: cacheFormat, entries: bucket.shorts, private: isPrivate, preferredLang });
      }
      message = data.failed_channels > 0
        ? tr("yt.explore.subPartialFail", `일부 구독 채널(${data.failed_channels}개)을 가져오지 못했습니다. 수동 조회로 다시 시도할 수 있습니다.`, { count: data.failed_channels })
        : tr("yt.explore.subRefreshed", "구독 영상 목록을 갱신했습니다.");
    } catch {
      if (!authExpired) message = tr("yt.explore.subFailed", "구독 영상 목록을 가져오지 못했습니다. 수동 조회로 다시 시도할 수 있습니다.");
    } finally {
      busy = false;
      render();
    }
  }

  async function lookup(channels = visibleChannels(), types = tabs(), manual = false) {
    if (view === "subscriptions") return lookupSubscriptions(channels, manual);
    const now = Date.now();
    for (const channel of channels) {
      for (const type of types) {
        const key = cacheKey(channel, type);
        if (pending.has(key) || now - (attempted.get(key) ?? 0) < (manual ? manualCooldown : retryCooldown)) continue;
        const previous = cache.get(key);
        if (!manual && previous?.format === cacheFormat && now - previous.at < maxAge) continue;
        pending.set(key, { channel, type });
      }
    }
    if (busy || !pending.size) {
      if (manual && !busy) {
        message = tr("yt.explore.cooldown", "최근 조회한 목록입니다. 1분 간격으로 다시 조회할 수 있어요.");
        render();
      }
      return;
    }
    busy = true;
    let failed = 0;
    try {
      for (const [key, { channel, type }] of pending) {
        attempted.set(key, Date.now());
        message = tr("yt.explore.lookupChannel", "조회 중 · {name}", { name: channel.name });
        render();
        try {
          const params = new URLSearchParams({ channel: channel.key, tab: type });
          const response = await fetch("/api/media/youtube/channel-uploads?" + params, { signal: AbortSignal.timeout(47000) });
          if (!response.ok) throw new Error("Channel lookup failed");
          const { entries } = await response.json();
          if (!Array.isArray(entries)) throw new Error("Invalid response");
          if (!favorites.has(channel.key) && channel !== preview && !account.channels.has(channel.key)) continue;
          setCacheEntry(key, { at: Date.now(), format: cacheFormat, entries, private: account.channels.has(channel.key) && !favorites.has(channel.key) });
          persist();
        } catch { failed++; }
        finally { pending.delete(key); }
      }
    } finally {
      busy = false;
      message = failed
        ? tr("yt.explore.lookupPartialFail", "목록 {count}개를 가져오지 못했습니다. 수동 조회로 다시 시도할 수 있습니다.", { count: failed })
        : tr("yt.explore.lookupDone", "영상 목록을 갱신했습니다.");
      render();
    }
  }

  function switchView(next, { userInitiated = false } = {}) {
    if (userInitiated) autoHomeSwitchCanceled = true;
    const changed = view !== next;
    if (changed) {
      scrollPositions.set(view, grid.scrollTop);
      view = next;
      grid.scrollTop = 0;
    }
    if (view === "favorites" || view === "subscriptions") updateChannelOptions();
    render();
    if (changed) grid.scrollTop = scrollPositions.get(view) || 0;
    if (view === "home" && isDesktopHomeSupported()) {
      try {
        const ret = window.pywebview.api.get_youtube_home_state?.();
        if (ret && typeof ret.then === "function") {
          void ret.then((st) => {
            applyHomeStatePayload(st);
            if (view === "home") renderHomeBrowser();
          }).catch(() => {});
        }
      } catch {}
    }
    if (view === "favorites" && shelf === "feed") void lookup();
    if (view === "subscriptions") void checkAccount();
    if (view === "recent" && Date.now() - recentCheckedAt > 30000) {
      recentCheckedAt = Date.now();
      void fetchServerRecentVideos().then(() => {
        if (view === "recent" || view === "search") render();
      });
    }
  }

  async function findVideos(append = false) {
    const query = (append ? search.query : searchInput.value).trim().replace(/\s+/g, " ");
    if (!query || search.loading || (append && !search.hasMore)) return;
    const page = append ? search.page + 1 : 1;
    if (!append) {
      search = { query, page: 0, entries: [], hasMore: false, error: "", loading: false };
      if (view === "search") grid.scrollTop = 0;
    }
    search.error = "";
    search.loading = true;
    switchView("search", { userInitiated: true });
    if (!append) {
      grid.scrollTop = 0;
      scrollPositions.set("search", 0);
    }
    const key = JSON.stringify([query.toLocaleLowerCase(), page]);
    try {
      let data = searchCache.get(key);
      if (!data || Date.now() - data.at >= 600000) {
        const params = new URLSearchParams({ q: query, page });
        const response = await fetch("/api/media/youtube/search?" + params, { signal: AbortSignal.timeout(40000) });
        if (!response.ok) throw new Error("Search unavailable");
        const result = await response.json();
        if (!Array.isArray(result.entries)) throw new Error("Invalid results");
        data = { ...result, at: Date.now() };
        searchCache.set(key, data);
        if (searchCache.size > 16) searchCache.delete(searchCache.keys().next().value);
      }
      const entries = new Map(search.entries.map(item => [item.id, item]));
      for (const item of data.entries) {
        if (/^[A-Za-z0-9_-]{11}$/.test(item?.id || "")) entries.set(item.id, item);
      }
      search.entries = [...entries.values()];
      search.page = page;
      search.hasMore = data.has_more === true && page < 3;
    } catch {
      search.error = tr("yt.explore.searchErr", "YouTube 검색을 완료하지 못했습니다. 잠시 뒤 다시 시도하세요.");
    } finally {
      search.loading = false;
      if (view === "search") render();
      else searchSubmit.disabled = false;
    }
  }

  function renderAccount() {
    const buttonFor = name => accountTools.querySelector("[data-account-" + name + "]");
    accountTools.classList.toggle("is-disconnected", !account.connected);
    accountTools.querySelector(".youtube-account-intro").classList.toggle("is-connected", account.connected);
    buttonFor("title").hidden = account.connected;
    buttonFor("message").textContent = account.message || (account.statusError ?
      tr("yt.explore.accStatusErr", "SnapPlayer에서 계정 상태를 확인하지 못했습니다. 잠시 뒤 다시 확인해 주세요.") : account.connected ?
      account.loaded && !account.channels.size ? tr("yt.explore.accNoSubs", "구독한 채널이 없습니다.") :
        tr("yt.explore.accConnectedMsg", "{name} 연결됨 · 구독 채널 {count}개 불러옴", { name: account.channelName || "YouTube", count: account.channels.size }) :
      account.pending ? tr("yt.explore.accPendingMsg", "기본 브라우저에서 Google 로그인과 동의를 완료한 뒤 돌아오세요.") :
      !account.checked ? tr("yt.explore.accCheckingMsg", "계정을 연결하면 이곳에서 구독 채널의 새 영상을 볼 수 있습니다. 연결 가능 여부를 확인 중입니다.") :
      account.configured ? tr("yt.explore.accReadyMsg", "기본 브라우저에서 로그인하면 구독 목록을 읽어옵니다. 검색, 재생, 즐겨찾기는 계정 연결 없이 사용할 수 있습니다.") :
      tr("yt.explore.accUnavailableMsg", "이 버전에서는 계정 연결을 사용할 수 없어요. 브라우저에서 YouTube 구독 목록을 바로 열 수 있습니다."));
    buttonFor("connect").hidden = !account.configured || account.connected;
    buttonFor("connect").disabled = account.busy || account.pending;
    buttonFor("connect").textContent = account.pending
      ? tr("yt.explore.accWaitingLogin", "브라우저에서 로그인 대기 중")
      : tr("yt.explore.accountConnect", "Google 계정으로 연결");
    buttonFor("retry").hidden = !account.statusError;
    buttonFor("retry").disabled = account.checking;
    buttonFor("home").hidden = account.connected || account.pending;
    buttonFor("disconnect").hidden = !account.connected && !account.pending;
    buttonFor("disconnect").textContent = account.pending
      ? tr("yt.explore.accCancelConnect", "연결 취소")
      : tr("yt.explore.accountDisconnect", "연결 해제");
    buttonFor("disconnect").disabled = account.busy;
    buttonFor("sync").hidden = !account.connected;
    buttonFor("sync").disabled = account.busy;
    buttonFor("more").hidden = !account.connected || !account.cursor;
    buttonFor("more").disabled = account.busy;
    const favorite = buttonFor("favorite");
    favorite.hidden = !account.connected || !account.selected;
    favorite.textContent = favorites.has(account.selected)
      ? tr("yt.explore.favEditTitle", "즐겨찾기 편집")
      : tr("yt.explore.accountAddFav", "즐겨찾기에 추가");
  }

  async function accountRequest(action, method = "GET") {
    const response = await fetch("/api/youtube-account/" + action, { method, signal: AbortSignal.timeout(24000) });
    const data = await response.json();
    if (!response.ok) throw Object.assign(new Error(data.detail || tr("yt.explore.accReqFail", "계정 요청에 실패했습니다.")), { status: response.status });
    return data;
  }

  function clearSubscriptions() {
    account.channels.clear();
    account.cursor = account.selected = "";
    account.loaded = false;
    for (const [key, { channel }] of pending) {
      if (!favorites.has(channel.key) && channel !== preview) pending.delete(key);
    }
    for (const [key, entry] of cache) {
      if (entry.private) cache.delete(key);
    }
  }

  async function syncSubscriptions({ append = false, refresh = false } = {}) {
    if (!account.connected || account.busy) return;
    account.busy = true;
    account.message = tr("yt.explore.accLoadingSubs", "구독 목록을 불러오는 중…");
    render();
    try {
      const params = new URLSearchParams({ cursor: append ? account.cursor : "", refresh });
      const data = await accountRequest("subscriptions?" + params);
      if (!append) account.channels.clear();
      for (const channel of data.channels) {
        if (/^channel\/UC[A-Za-z0-9_-]{22}$/.test(channel.key)) account.channels.set(channel.key, channel);
      }
      account.cursor = data.cursor || "";
      account.loaded = true;
      if (!account.channels.has(account.selected)) account.selected = "";
      account.message = "";
      if (view === "subscriptions") {
        updateChannelOptions();
        void lookup(visibleChannels(), tabs(), refresh);
      }
    } catch (error) {
      if (error.status === 401) {
        account.connected = false;
        clearSubscriptions();
      }
      account.message = error.message;
    } finally {
      account.busy = false;
      if (view === "subscriptions") render();
    }
  }

  async function checkAccount() {
    clearTimeout(account.timer);
    if (!dialog.open || view !== "subscriptions" || account.busy || account.checking) return;
    const generation = account.generation;
    account.checking = true;
    renderAccount();
    try {
      const data = await accountRequest("status");
      if (generation !== account.generation) return;
      if (typeof data.configured !== "boolean") throw new Error("Invalid account status");
      account.checked = true;
      account.statusError = false;
      account.configured = data.configured;
      account.pending = data.pending;
      if (!data.connected) clearSubscriptions();
      account.connected = data.connected;
      account.channelName = data.channel_name || "";
      account.message = data.message || "";
      if (persistedOauthConnected !== Boolean(data.connected)) {
        persistedOauthConnected = Boolean(data.connected);
        persist();
      }
      if (view === "subscriptions") {
        updateChannelOptions();
        render();
        if (account.connected && !account.loaded) void syncSubscriptions();
      }
    } catch {
      if (generation !== account.generation) return;
      account.statusError = true;
      account.message = tr("yt.explore.accCheckErr", "계정 연결 상태를 확인하지 못했습니다.");
      if (view === "subscriptions") render();
    } finally {
      account.checking = false;
      if (view === "subscriptions") renderAccount();
    }
    if (account.pending) account.timer = setTimeout(checkAccount, 1800);
  }

  async function changeAccount(action) {
    if (account.busy) return;
    account.generation++;
    account.busy = true;
    render();
    try {
      const data = await accountRequest(action, "POST");
      if (action === "connect") {
        account.pending = true;
        account.message = "";
      } else {
        account.connected = account.pending = false;
        persistedOauthConnected = false;
        persist();
        clearSubscriptions();
        account.message = data.revoked ? "" :
          tr("yt.explore.accDisconnectedMsg", "앱에서 연결을 해제했습니다. Google 계정에서 앱 권한을 직접 제거할 수 있습니다.");
      }
    } catch (error) {
      account.message = error.message;
    } finally {
      account.busy = false;
      render();
      if (account.pending) account.timer = setTimeout(checkAccount, 700);
    }
  }

  accountTools.querySelector("[data-account-connect]").onclick = () => changeAccount("connect");
  accountTools.querySelector("[data-account-retry]").onclick = checkAccount;
  accountTools.querySelector("[data-account-disconnect]").onclick = () => changeAccount("disconnect");
  accountTools.querySelector("[data-account-sync]").onclick = () => syncSubscriptions({ refresh: true });
  accountTools.querySelector("[data-account-more]").onclick = () => syncSubscriptions({ append: true });
  accountTools.querySelector("[data-account-favorite]").onclick = () => {
    const channel = account.channels.get(account.selected);
    if (channel) saveFavorite("channel", channel.key, channel);
  };

  function updateChannelOptions() {
    const subscriptions = view === "subscriptions";
    const subLabel = account.channels.size > maxSubscriptionFeedChannels
      ? tr("yt.explore.subTopCount", `구독 모아보기 · 처음 ${maxSubscriptionFeedChannels}개 채널`, { count: maxSubscriptionFeedChannels })
      : account.channels.size
        ? tr("yt.explore.subAllCount", `구독 모아보기 · 전체 ${account.channels.size}개 채널`, { count: account.channels.size })
        : tr("yt.explore.subAll", "구독 모아보기");
    select.replaceChildren(new Option(subscriptions ? subLabel : tr("yt.explore.favAll", "모든 즐겨찾기 채널"), ""));
    const choices = subscriptions ? new Map(account.channels) : new Map(grouped(favorites).map(channel => [channel.key, channel]));
    if (!subscriptions && preview) choices.set(preview.key, preview);
    for (const choice of choices.values()) select.add(new Option(choice.name, choice.key));
    select.value = subscriptions ? account.selected : selected;
  }

  async function probeAccountForAutoHome() {
    if (!isDesktopHomeSupported()) return;
    try {
      const homeRet = window.pywebview?.api?.get_youtube_home_state?.();
      if (homeRet && typeof homeRet.then === "function") {
        const st = await homeRet.catch(() => null);
        applyHomeStatePayload(st);
      }
    } catch {}
    if (!account.checked) {
      try {
        const data = await accountRequest("status");
        if (typeof data?.configured === "boolean") {
          account.checked = true;
          account.configured = data.configured;
          account.pending = Boolean(data.pending);
          account.connected = Boolean(data.connected);
          account.channelName = data.channel_name || "";
          account.message = data.message || "";
          persistedOauthConnected = account.connected;
          persist();
        }
      } catch {}
    }
    if (dialog.open && !autoHomeSwitchCanceled && view !== "home" && hasYoutubeAccountSession()) {
      switchView("home");
    }
  }

  function openLibrary(channel = null, restore = false) {
    autoHomeSwitchCanceled = Boolean(channel?.key);
    if (!restore) {
      preview = channel?.key ? channel : null;
      selected = preview?.key || "";
      if (preview) shelf = "feed";
      tab = "all";
      message = "";
    }
    const isInitialOpen = !hasOpenedExplore;
    hasOpenedExplore = true;
    const preferHomeOnEntry = !channel?.key && isDesktopHomeSupported() && hasYoutubeAccountSession();
    const targetView = channel?.key
      ? "favorites"
      : preferHomeOnEntry && (!restore || isInitialOpen)
      ? "home"
      : restore
      ? view
      : "favorites";
    if (!dialog.open) dialog.showModal();
    switchView(targetView);
    if (restore && view === targetView) grid.scrollTop = scrollPositions.get(view) || 0;
    if (!channel?.key && (!restore || isInitialOpen)) {
      void probeAccountForAutoHome();
    }
  }

  function showProfile(trigger) {
    if (menu.matches(":popover-open")) {
      menu.hidePopover();
      return;
    }
    const channel = currentChannel();
    if (!channel) return;
    const heading = document.createElement("div");
    heading.className = "channel-profile-heading";
    const identity = document.createElement("div");
    identity.textContent = channel.name;
    if (channel.key?.startsWith("@")) {
      const handle = document.createElement("small");
      handle.textContent = channel.key;
      identity.append(handle);
    }
    heading.append(avatar(channel), identity);
    const toggle = button(
      favorites.has(channel.key) ? tr("yt.explore.chEditFav", "채널 즐겨찾기 편집") : tr("yt.explore.chAddFav", "채널 즐겨찾기에 저장"),
      () => {
      menu.hidePopover();
      saveFavorite("channel", channel.key, channel);
    });
    toggle.disabled = !channel.key;
    const home = button(tr("yt.explore.chHome", "YouTube 채널 홈 ↗"), () => {
      menu.hidePopover();
      window.open("https://www.youtube.com/" + channel.key, "_blank", "noopener,noreferrer");
    });
    home.disabled = !channel.key;
    menu.replaceChildren(heading, toggle, home, button(tr("topbar.open.channelLibrary", "채널 라이브러리"), () => {
      menu.hidePopover();
      openLibrary(channel);
    }));
    const rect = profile.getBoundingClientRect();
    menu.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - 220)) + "px";
    menu.style.bottom = Math.max(8, window.innerHeight - rect.top + 8) + "px";
    menu.showPopover();
    trigger.setAttribute("aria-expanded", "true");
    menu.querySelector("button:enabled")?.focus();
    const observer = new MutationObserver(() => {
      if (!currentChannel() || currentChannel()?.key !== channel.key || profile.classList.contains("hidden")) {
        menu.hidePopover();
      }
    });
    observer.observe(profile, { attributes: true, attributeFilter: ["class", "data-avatar-key"] });
    function onClose() {
      if (menu.matches(":popover-open")) return;
      observer.disconnect();
      menu.removeEventListener("toggle", onClose);
    }
    menu.addEventListener("toggle", onClose);
  }

  menu.addEventListener("toggle", () => {
    for (const trigger of document.querySelectorAll('[aria-controls="channelProfileMenu"]')) {
      trigger.setAttribute("aria-expanded", String(menu.matches(":popover-open")));
    }
  });
  document.getElementById("liveMediaMetaText")?.addEventListener("click", event => {
    const trigger = event.target.closest(".channel-profile-trigger");
    if (trigger) showProfile(trigger);
  });
  profile.onclick = () => showProfile(profile);
  window.addEventListener("resize", () => {
    if (menu.matches(":popover-open")) menu.hidePopover();
    if (dialog.open && view === "home") syncYoutubeHomeBrowser();
  });
  if (typeof document.addEventListener === "function") {
    document.addEventListener("visibilitychange", () => syncYoutubeHomeBrowser());
  }
  if (typeof ResizeObserver === "function" && homeStage) {
    new ResizeObserver(() => {
      if (dialog.open && view === "home") syncYoutubeHomeBrowser();
    }).observe(homeStage);
  }
  for (const actionBtn of dialog.querySelectorAll("[data-home-action]")) {
    actionBtn.onclick = () => runYoutubeHomeCommand(actionBtn.dataset.homeAction);
  }
  document.getElementById("openChannelLibrary")?.addEventListener("click", () => {
    document.getElementById("playerOpenMenu")?.classList.add("hidden");
    document.getElementById("playerOpenMenuBtn")?.setAttribute("aria-expanded", "false");
    openLibrary();
  });
  document.getElementById("openYoutubeExplore")?.addEventListener("click", () => {
    openLibrary(null, true);
    if (!searchInput.value) searchInput.focus();
  });
  function saveCurrentVideo() {
    const path = state.liveVideoPath;
    if (!path) {
      showToast(tr("mod.chOpenVideoFirst", "저장할 영상을 먼저 열어주세요."));
      return;
    }
    const id = isYouTubeUrl(path) ? extractYouTubeVideoIdClient(path) : "";
    const meta = state.liveMediaMeta || {};
    saveFavorite("video", recentMediaKey(path), videoFavorite({
      id: id || path,
      type: id ? (isRecentShortsPath(path) ? "shorts" : "videos") : "local",
      title: state.liveMediaTitle || meta.title || path.split(/[\\/]/).pop(),
      channel: { name: meta.uploader || (id ? "YouTube" : tr("mod.localFileLabel", "로컬 파일")), avatar: meta.channel_avatar },
      duration: meta.duration_sec || state.liveDurationSec,
      view_count: meta.view_count,
      upload_date: meta.upload_date,
    }, path));
  }
  document.getElementById("saveCurrentVideoFavorite")?.addEventListener("click", () => {
    closeAllToolbarDropdowns();
    saveCurrentVideo();
  });
  document.getElementById("openYoutubeAccountSettings")?.addEventListener("click", () => {
    closeSettingsModal();
    if (!dialog.open) dialog.showModal();
    switchView("subscriptions", { userInitiated: true });
  });
  dialog.addEventListener("close", () => syncYoutubeHomeBrowser(false));
  dialog.addEventListener("cancel", () => {
    scrollPositions.set(view, grid.scrollTop);
    syncYoutubeHomeBrowser(false);
  });
  dialog.addEventListener("click", event => {
    if (event.target === dialog) closeExplorer();
  });
  form.addEventListener("submit", event => { event.preventDefault(); void findVideos(); });
  more.addEventListener("click", () => void findVideos(true));
  for (const control of dialog.querySelectorAll("[data-view]")) {
    control.onclick = () => switchView(control.dataset.view, { userInitiated: true });
  }
  searchTools.addEventListener("change", () => { grid.scrollTop = 0; render(); });
  dialog.querySelector("[data-close]").onclick = closeExplorer;
  const changeList = () => { message = ""; grid.scrollTop = 0; render(); void lookup(); };
  function changeShelf() {
    selected = "";
    preview = null;
    message = "";
    grid.scrollTop = 0;
    updateChannelOptions();
    render();
    if (shelf === "feed") void lookup();
  }
  groupSelect.onchange = () => { groupFilter = groupSelect.value; changeShelf(); };
  shelfFilter.oninput = () => { grid.scrollTop = 0; render(); };
  shelfTools.querySelector("[data-manage-groups]").onclick = manageGroups;
  for (const control of shelfTools.querySelectorAll("[data-shelf]")) {
    control.onclick = () => { shelf = control.dataset.shelf; changeShelf(); };
  }
  select.onchange = () => {
    if (view === "subscriptions") account.selected = select.value;
    else selected = select.value;
    changeList();
  };
  sort.onchange = () => { grid.scrollTop = 0; render(); };
  refresh.onclick = () => lookup(visibleChannels(), tabs(), true);
  for (const control of dialog.querySelectorAll("[data-tab]")) {
    control.onclick = () => { tab = control.dataset.tab; changeList(); };
  }
  setInterval(() => {
    if (!dialog.open) return;
    const now = Date.now();
    for (const time of grid.querySelectorAll("time")) {
      time.textContent = formatUploadTime({ milliseconds: Date.parse(time.dateTime), precision: time.dataset.precision }, now);
    }
  }, 30000);
  window.SnapI18n?.apply?.(dialog);
  window.addEventListener("snapplayer:langchange", () => {
    menu.setAttribute("aria-label", tr("channel.menuAria", "채널 메뉴"));
    window.SnapI18n?.apply?.(dialog);
    if (view === "favorites" || view === "subscriptions") updateChannelOptions();
    render();
    if (dialog.open && view === "subscriptions" && account.connected) {
      void lookup();
    }
  });
})();
