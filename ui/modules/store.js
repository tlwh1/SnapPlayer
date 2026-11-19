// 경량 Pub/Sub 반응형 상태 스토어 (브라우저 전역 + Node CommonJS 테스트 겸용)

(function attachStoreModule(root) {
  function createStore(initialState = {}) {
    const state = { ...initialState };
    const listeners = new Map();

    function _notifyTopic(topic, payload) {
      const bucket = listeners.get(topic);
      if (!bucket || bucket.size === 0) return;
      for (const fn of Array.from(bucket)) {
        try {
          fn(payload, state, topic);
        } catch (err) {
          if (typeof console !== "undefined" && typeof console.warn === "function") {
            console.warn(`[SubstreamStore] subscriber error on "${topic}":`, err);
          }
        }
      }
    }

    function emit(topic, payload) {
      const key = String(topic || "").trim();
      if (!key) return;
      _notifyTopic(key, payload);
      if (key !== "*") {
        _notifyTopic("*", { topic: key, payload });
      }
    }

    function get(key) {
      return state[key];
    }

    function set(key, value) {
      const prev = state[key];
      state[key] = value;
      if (!Object.is(prev, value)) {
        emit(key, { key, value, prev });
      }
      return value;
    }

    function patch(partial = {}) {
      if (!partial || typeof partial !== "object") return state;
      const changed = [];
      for (const [k, v] of Object.entries(partial)) {
        const prev = state[k];
        if (!Object.is(prev, v)) {
          state[k] = v;
          changed.push({ key: k, value: v, prev });
        }
      }
      for (const item of changed) {
        emit(item.key, item);
      }
      return state;
    }

    function subscribe(topics, fn) {
      if (typeof fn !== "function") return () => {};
      const list = Array.isArray(topics) ? topics : [topics];
      const cleanTopics = list.map((t) => String(t || "").trim()).filter(Boolean);
      cleanTopics.forEach((topic) => {
        if (!listeners.has(topic)) listeners.set(topic, new Set());
        listeners.get(topic).add(fn);
      });
      return () => {
        cleanTopics.forEach((topic) => {
          const bucket = listeners.get(topic);
          if (!bucket) return;
          bucket.delete(fn);
          if (bucket.size === 0) listeners.delete(topic);
        });
      };
    }

    function subscriberCount(topic = null) {
      if (topic) {
        return listeners.get(String(topic))?.size || 0;
      }
      let total = 0;
      listeners.forEach((setObj) => {
        total += setObj.size;
      });
      return total;
    }

    return { state, get, set, patch, subscribe, emit, subscriberCount };
  }

  const api = { createStore };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.SubstreamStore = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
