import { reactive, ref } from "vue";
import type { ChatMessage, ReferenceMetadata, ReferencesSplitPayload } from "../types";

const MAX_HISTORY_MESSAGES = 8;

function extractCitedIdsClientSide(text: string): Set<number> {
  const cited = new Set<number>();
  const re = /\[REF:\s*([\d\s,、/]+)\]/gi;
  let m: RegExpExecArray | null = re.exec(text);
  while (m !== null) {
    const group = m[1] ?? "";
    for (const part of group.split(/[,、/\s]+/)) {
      const n = Number.parseInt(part.trim(), 10);
      if (!Number.isNaN(n)) {
        cited.add(n);
      }
    }
    m = re.exec(text);
  }
  return cited;
}

export function useChatStream() {
  const messages = ref<ChatMessage[]>([]);
  const isGenerating = ref(false);
  const referencesMap = reactive<Record<number, ReferenceMetadata>>({});
  let abortController: AbortController | null = null;

  function stopGeneration() {
    if (abortController) {
      abortController.abort();
      abortController = null;
    }
    isGenerating.value = false;
  }

  function clearConversation() {
    stopGeneration();
    messages.value = [];
  }

  /** 組裝多輪對話歷史（保留 [REF:id] 標記，供後端帶入前輪引用文件脈絡） */
  function buildHistoryPayload(upToIndex: number) {
    return messages.value
      .slice(0, upToIndex)
      .filter((m) => !m.error && !m.isStreaming && m.content.trim().length > 0)
      .map((m) => ({
        role: m.role,
        content: m.content.replace(/\n\n\*\(已中止回答生成\)\*$/, ""),
      }))
      .slice(-MAX_HISTORY_MESSAGES);
  }

  async function streamAssistantReply(query: string, assistantMsg: ChatMessage, historyEndIdx: number) {
    const historyPayload = buildHistoryPayload(historyEndIdx);

    isGenerating.value = true;
    abortController = new AbortController();

    let candidateList: ReferenceMetadata[] = [];
    let receivedFinalSplit = false;
    let receivedDone = false;

    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        body: JSON.stringify({
          query,
          history: historyPayload,
        }),
        signal: abortController.signal,
      });

      if (!response.ok) {
        const errText = await response.text().catch(() => "");
        throw new Error(errText || `HTTP ${response.status}`);
      }

      if (!response.body) {
        throw new Error("伺服器未回傳 SSE 串流內容");
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      const handleEventBlock = (rawEventBlock: string) => {
        let eventName = "message";
        const dataLines: string[] = [];

        for (const line of rawEventBlock.split("\n")) {
          if (line.startsWith("event:")) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            // SSE 規範：僅移除 `data:` 後第一個空白，保留內容本身的空白與換行
            const value = line.slice(5);
            dataLines.push(value.startsWith(" ") ? value.slice(1) : value);
          }
        }

        const dataPayload = dataLines.join("\n");
        if (!dataPayload) return;

        if (eventName === "candidates") {
          try {
            const candidates = JSON.parse(dataPayload) as ReferenceMetadata[];
            candidateList = candidates;
            for (const item of candidates) {
              referencesMap[item.id] = item;
            }
          } catch (err) {
            console.error("解析 candidates 事件失敗:", err);
          }
        } else if (eventName === "token") {
          try {
            const parsed = JSON.parse(dataPayload) as { content?: string };
            if (parsed.content) {
              assistantMsg.content += parsed.content;
            }
          } catch {
            // 略過非 JSON keep-alive 封包
          }
        } else if (eventName === "references") {
          try {
            const parsedRefs = JSON.parse(dataPayload) as ReferencesSplitPayload;
            assistantMsg.citedReferences = parsedRefs.cited ?? [];
            for (const item of assistantMsg.citedReferences) {
              referencesMap[item.id] = item;
            }
            receivedFinalSplit = true;
          } catch (err) {
            console.error("解析 references 事件失敗:", err);
          }
        } else if (eventName === "error") {
          try {
            const parsedErr = JSON.parse(dataPayload) as { error?: string };
            assistantMsg.error = parsedErr.error || "推論過程發生錯誤";
          } catch {
            assistantMsg.error = dataPayload;
          }
        } else if (eventName === "done") {
          receivedDone = true;
          assistantMsg.isStreaming = false;
        }
      };

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        buffer = buffer.replace(/\r\n/g, "\n");

        let boundaryIdx = buffer.indexOf("\n\n");
        while (boundaryIdx !== -1) {
          handleEventBlock(buffer.slice(0, boundaryIdx));
          buffer = buffer.slice(boundaryIdx + 2);
          boundaryIdx = buffer.indexOf("\n\n");
        }
      }

      // 沖刷解碼器與最後一個未以空白行結尾的事件，避免遺失最後一段文字
      buffer += decoder.decode();
      buffer = buffer.replace(/\r\n/g, "\n").trim();
      if (buffer) {
        handleEventBlock(buffer);
      }

      if (!receivedDone && !assistantMsg.error) {
        assistantMsg.incomplete = true;
      }
    } catch (err: unknown) {
      if (err instanceof DOMException && err.name === "AbortError") {
        assistantMsg.content += "\n\n*(已中止回答生成)*";
      } else if (assistantMsg.content.trim().length > 0) {
        // 已產出部分內容時保留文字，標記為未完成並提供重新生成
        assistantMsg.incomplete = true;
      } else {
        assistantMsg.error =
          err instanceof Error
            ? err.message
            : "連線至後端服務失敗，請確認 Rust API 與 Ollama 狀態。";
      }
    } finally {
      if (!receivedFinalSplit && candidateList.length > 0) {
        const citedIds = extractCitedIdsClientSide(assistantMsg.content);
        assistantMsg.citedReferences = candidateList.filter((r) => citedIds.has(r.id));
      }
      assistantMsg.isStreaming = false;
      isGenerating.value = false;
      abortController = null;
    }
  }

  async function sendMessage(rawQuery: string) {
    const query = rawQuery.trim();
    if (!query || isGenerating.value) return;

    const userMsg: ChatMessage = {
      id: `u-${Date.now()}`,
      role: "user",
      content: query,
    };

    const assistantMsg: ChatMessage = reactive({
      id: `a-${Date.now() + 1}`,
      role: "assistant",
      content: "",
      isStreaming: true,
      citedReferences: [],
    });

    const historyEndIdx = messages.value.length;
    messages.value.push(userMsg, assistantMsg);
    await streamAssistantReply(query, assistantMsg, historyEndIdx);
  }

  /** 針對中斷、錯誤或不滿意的回答，以相同提問與相同上文重新生成 */
  async function regenerateMessage(assistantMsgId: string) {
    if (isGenerating.value) return;
    const idx = messages.value.findIndex((m) => m.id === assistantMsgId);
    if (idx < 1) return;
    const userMsg = messages.value[idx - 1];
    if (!userMsg || userMsg.role !== "user") return;

    const freshAssistant: ChatMessage = reactive({
      id: `a-${Date.now()}`,
      role: "assistant",
      content: "",
      isStreaming: true,
      citedReferences: [],
    });
    messages.value.splice(idx, 1, freshAssistant);
    await streamAssistantReply(userMsg.content, freshAssistant, idx - 1);
  }

  return {
    messages,
    isGenerating,
    referencesMap,
    sendMessage,
    regenerateMessage,
    stopGeneration,
    clearConversation,
  };
}
