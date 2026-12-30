"use client";

import { useEffect, useRef, useState } from "react";
import { API_BASE_URL, api } from "@/lib/api";
import type { TaskDetail } from "@/types/api";

const TERMINAL_STATUSES = new Set([
  "completed",
  "failed",
  "blocked",
  "incomplete",
  "needs_review",
  "needs_clarification",
  "partial",
]);

export function useTaskStream(executionId: string, initialTask: TaskDetail | null) {
  const [task, setTask] = useState<TaskDetail | null>(initialTask);
  const [connectionMode, setConnectionMode] = useState<"sse" | "polling" | "closed">("sse");
  const seenIdsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (initialTask) setTask(initialTask);
  }, [initialTask]);

  useEffect(() => {
    if (!executionId) return;
    if (task && TERMINAL_STATUSES.has(task.status)) {
      setConnectionMode("closed");
      return;
    }

    let closed = false;
    let pollTimer: ReturnType<typeof setInterval> | null = null;
    let eventSource: EventSource | null = null;

    const startPolling = () => {
      if (closed || pollTimer) return;
      setConnectionMode("polling");
      pollTimer = setInterval(async () => {
        if (closed) return;
        try {
          const latest = await api.getTask(executionId);
          setTask(latest);
          if (TERMINAL_STATUSES.has(latest.status)) {
            setConnectionMode("closed");
            if (pollTimer) clearInterval(pollTimer);
          }
        } catch {
          // Keep trying softly on transient errors.
        }
      }, 3000);
    };

    if (typeof window !== "undefined" && "EventSource" in window) {
      setConnectionMode("sse");
      eventSource = new EventSource(`${API_BASE_URL}/api/tasks/${encodeURIComponent(executionId)}/stream`);

      eventSource.addEventListener("state", (event) => {
        const msg = event as MessageEvent<string>;
        if (msg.lastEventId && seenIdsRef.current.has(msg.lastEventId)) {
          return;
        }
        if (msg.lastEventId) {
          seenIdsRef.current.add(msg.lastEventId);
        }
        try {
          const parsed = JSON.parse(msg.data) as TaskDetail;
          setTask(parsed);
        } catch {
          // Ignore malformed event payloads.
        }
      });

      eventSource.addEventListener("complete", () => {
        setConnectionMode("closed");
        eventSource?.close();
      });

      eventSource.onerror = () => {
        eventSource?.close();
        startPolling();
      };
    } else {
      startPolling();
    }

    return () => {
      closed = true;
      eventSource?.close();
      if (pollTimer) clearInterval(pollTimer);
    };
  }, [executionId, task?.status]);

  return { task, connectionMode };
}
