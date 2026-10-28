import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type PointerEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, CircleCheck, Globe, Loader2, RotateCw, X } from "lucide-react";
import { api } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { errorMessage, sourceHost } from "@/appUtils";
import { useLibraryContext } from "@/state/library";
import { useStatus } from "@/state/status";
import type { BrowserEvent, BrowserState } from "@/types";

const FRAME_INTERVAL_MS = 150;
const RETRY_INTERVAL_MS = 2000;
const HIDDEN_INTERVAL_MS = 1000;
const RESIZE_DEBOUNCE_MS = 150;
const MULTI_CLICK_MS = 500;
const TAP_SLOP_PX = 8;
const WHEEL_LINE_PX = 40;
const WHEEL_PAGE_PX = 800;
const QIDIAN_URL = "https://www.qidian.com/";
const MOUSE_BUTTONS = ["left", "middle", "right"] as const;
// Modifiers travel with the key they modify; the rest come from dead keys or IME composition.
const SKIPPED_KEYS = new Set([
  "Alt", "AltGraph", "CapsLock", "Compose", "Control", "Dead", "Fn", "FnLock", "Hyper", "Meta",
  "NumLock", "OS", "Process", "ScrollLock", "Shift", "Super", "Symbol", "SymbolLock", "Unidentified",
]);

type PagePoint = { x: number; y: number; scale: number };
type Touch = { id: number; startX: number; startY: number; lastX: number; lastY: number; moved: boolean };

/** Maps a pointer position on the shown frame to page coordinates in the remote browser. */
function pagePoint(image: HTMLImageElement | null, clientX: number, clientY: number): PagePoint | null {
  if (!image?.naturalWidth) return null;
  const rect = image.getBoundingClientRect();
  if (!rect.width || !rect.height) return null;
  const scale = image.naturalWidth / rect.width;
  const clamp = (value: number, max: number) => Math.max(0, Math.min(max - 1, value));
  return {
    x: clamp((clientX - rect.left) * scale, image.naturalWidth),
    y: clamp((clientY - rect.top) * (image.naturalHeight / rect.height), image.naturalHeight),
    scale,
  };
}

function keyCombo(event: KeyboardEvent) {
  const parts = [];
  if (event.ctrlKey) parts.push("Control");
  if (event.altKey) parts.push("Alt");
  if (event.metaKey) parts.push("Meta");
  // A printable key already carries Shift in its character.
  if (event.shiftKey && event.key.length > 1) parts.push("Shift");
  parts.push(event.key === " " ? "Space" : event.key);
  return parts.join("+");
}

function sameState(a: BrowserState | null, b: BrowserState) {
  return !!a && a.url === b.url && a.title === b.title && a.tabs === b.tabs && a.qidian_logged_in === b.qidian_logged_in;
}

export function BrowserPage() {
  const showStatus = useStatus();
  const { qidianAuth, refreshQidianAuth } = useLibraryContext();
  const [searchParams, setSearchParams] = useSearchParams();
  const [state, setState] = useState<BrowserState | null>(null);
  const [frame, setFrame] = useState("");
  const [frameError, setFrameError] = useState("");
  const [address, setAddress] = useState("");
  const [editingAddress, setEditingAddress] = useState(false);
  const stageRef = useRef<HTMLDivElement>(null);
  const imageRef = useRef<HTMLImageElement>(null);
  const pending = useRef<BrowserEvent[]>([]);
  const sending = useRef(false);
  const wakeFrames = useRef(() => {});
  const lastClick = useRef({ time: 0, x: 0, y: 0, count: 0 });
  const touch = useRef<Touch | null>(null);
  const qidianBaseline = useRef<boolean | null>(null);
  const requestedUrl = searchParams.get("url");

  const applyState = useCallback((next: BrowserState) => {
    setState((current) => (sameState(current, next) ? current : next));
  }, []);

  // Events go out one request at a time so the remote page sees them in order.
  const flush = useCallback(async function flushEvents(): Promise<void> {
    if (sending.current || pending.current.length === 0) return;
    sending.current = true;
    const events = pending.current;
    pending.current = [];
    try {
      const { error, ...next } = await api.browserEvents(events);
      applyState(next);
      if (error) showStatus(error, true);
    } catch (error) {
      showStatus(errorMessage(error), true);
    } finally {
      sending.current = false;
      wakeFrames.current();
      void flushEvents();
    }
  }, [applyState, showStatus]);

  const send = useCallback((event: BrowserEvent) => {
    const queue = pending.current;
    const last = queue[queue.length - 1];
    // While a request is in flight only the latest pointer position matters,
    // and scrolling at the same spot adds up.
    if (event.type === "mousemove" && last?.type === "mousemove") {
      queue[queue.length - 1] = event;
    } else if (event.type === "wheel" && last?.type === "wheel") {
      queue[queue.length - 1] = { ...event, dx: last.dx + event.dx, dy: last.dy + event.dy };
    } else {
      queue.push(event);
    }
    void flush();
  }, [flush]);

  useEffect(() => {
    let stopped = false;
    let etag = "";
    let shown = "";
    const pause = (ms: number) =>
      new Promise<void>((resolve) => {
        const timer = window.setTimeout(done, ms);
        function done() {
          window.clearTimeout(timer);
          wakeFrames.current = () => {};
          resolve();
        }
        wakeFrames.current = done;
      });

    async function loop() {
      while (!stopped) {
        if (document.visibilityState === "hidden") {
          await pause(HIDDEN_INTERVAL_MS);
          continue;
        }
        try {
          const response = await fetch("/api/browser/frame", {
            cache: "no-store",
            headers: etag ? { "If-None-Match": etag } : {},
          });
          if (!response.ok && response.status !== 304) {
            const data = await response.json().catch(() => ({}));
            throw new Error(data.error || `Request failed: HTTP ${response.status}`);
          }
          const header = response.headers.get("X-Browser-State");
          if (header) applyState(JSON.parse(header));
          if (response.status === 200) {
            const url = URL.createObjectURL(await response.blob());
            // Decode first so swapping frames never flashes an empty image.
            const image = new Image();
            image.src = url;
            await image.decode().catch(() => undefined);
            if (stopped) {
              URL.revokeObjectURL(url);
              break;
            }
            setFrame(url);
            if (shown) URL.revokeObjectURL(shown);
            shown = url;
            etag = response.headers.get("ETag") || "";
          }
          setFrameError("");
          await pause(FRAME_INTERVAL_MS);
        } catch (error) {
          if (stopped) break;
          setFrameError(errorMessage(error));
          await pause(RETRY_INTERVAL_MS);
        }
      }
    }

    void loop();
    const onVisibilityChange = () => wakeFrames.current();
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      stopped = true;
      wakeFrames.current();
      document.removeEventListener("visibilitychange", onVisibilityChange);
      if (shown) URL.revokeObjectURL(shown);
    };
  }, [applyState]);

  // The remote viewport matches the stage, so frames show at 1:1.
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    let timer = 0;
    const report = () => send({ type: "resize", width: stage.clientWidth, height: stage.clientHeight });
    const observer = new ResizeObserver(() => {
      window.clearTimeout(timer);
      timer = window.setTimeout(report, RESIZE_DEBOUNCE_MS);
    });
    observer.observe(stage);
    report();
    return () => {
      observer.disconnect();
      window.clearTimeout(timer);
    };
  }, [send]);

  // React's wheel listener is passive, and the app itself must not scroll or zoom here.
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const point = pagePoint(imageRef.current, event.clientX, event.clientY);
      if (!point) return;
      const unit = event.deltaMode === 1 ? WHEEL_LINE_PX : event.deltaMode === 2 ? WHEEL_PAGE_PX : point.scale;
      send({ type: "wheel", x: point.x, y: point.y, dx: event.deltaX * unit, dy: event.deltaY * unit });
    };
    stage.addEventListener("wheel", onWheel, { passive: false });
    return () => stage.removeEventListener("wheel", onWheel);
  }, [send]);

  useEffect(() => {
    if (!requestedUrl) return;
    send({ type: "goto", url: requestedUrl });
    setSearchParams({}, { replace: true });
  }, [requestedUrl, send, setSearchParams]);

  const currentUrl = state?.url === "about:blank" ? "" : state?.url || "";
  useEffect(() => {
    if (!editingAddress) setAddress(currentUrl);
  }, [currentUrl, editingAddress]);

  useEffect(() => {
    if (!state) return;
    if (qidianBaseline.current === false && state.qidian_logged_in) {
      showStatus("Qidian login saved. Qidian downloads will use it.");
    }
    qidianBaseline.current = state.qidian_logged_in;
    if (state.qidian_logged_in !== qidianAuth.logged_in) void refreshQidianAuth();
  }, [qidianAuth.logged_in, refreshQidianAuth, showStatus, state]);

  function go(event: FormEvent) {
    event.preventDefault();
    const url = address.trim();
    if (!url) return;
    send({ type: "goto", url });
    stageRef.current?.focus({ preventScroll: true });
  }

  function clickCount(x: number, y: number) {
    const last = lastClick.current;
    const now = performance.now();
    const repeat = now - last.time < MULTI_CLICK_MS && Math.hypot(x - last.x, y - last.y) < 5;
    lastClick.current = { time: now, x, y, count: repeat ? (last.count % 3) + 1 : 1 };
    return lastClick.current.count;
  }

  function handlePointerDown(event: PointerEvent<HTMLDivElement>) {
    event.preventDefault();
    stageRef.current?.focus({ preventScroll: true });
    if (event.pointerType === "touch") {
      const { clientX: x, clientY: y } = event;
      touch.current = { id: event.pointerId, startX: x, startY: y, lastX: x, lastY: y, moved: false };
      return;
    }
    const point = pagePoint(imageRef.current, event.clientX, event.clientY);
    if (!point) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    const button = MOUSE_BUTTONS[event.button] ?? "left";
    send({ type: "mousedown", x: point.x, y: point.y, button, clicks: clickCount(point.x, point.y) });
  }

  function handlePointerMove(event: PointerEvent<HTMLDivElement>) {
    const point = pagePoint(imageRef.current, event.clientX, event.clientY);
    if (!point) return;
    if (event.pointerType !== "touch") {
      send({ type: "mousemove", x: point.x, y: point.y });
      return;
    }
    // Dragging a finger scrolls the page instead of selecting text.
    const current = touch.current;
    if (!current || current.id !== event.pointerId) return;
    if (!current.moved && Math.hypot(event.clientX - current.startX, event.clientY - current.startY) < TAP_SLOP_PX) return;
    const dx = (current.lastX - event.clientX) * point.scale;
    const dy = (current.lastY - event.clientY) * point.scale;
    touch.current = { ...current, lastX: event.clientX, lastY: event.clientY, moved: true };
    send({ type: "wheel", x: point.x, y: point.y, dx, dy });
  }

  function handlePointerUp(event: PointerEvent<HTMLDivElement>) {
    const point = pagePoint(imageRef.current, event.clientX, event.clientY);
    if (event.pointerType === "touch") {
      const current = touch.current;
      touch.current = null;
      if (!point || !current || current.id !== event.pointerId || current.moved) return;
      const clicks = clickCount(point.x, point.y);
      send({ type: "mousedown", x: point.x, y: point.y, clicks });
      send({ type: "mouseup", x: point.x, y: point.y, clicks });
      return;
    }
    if (!point) return;
    const button = MOUSE_BUTTONS[event.button] ?? "left";
    send({ type: "mouseup", x: point.x, y: point.y, button, clicks: lastClick.current.count });
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const { key } = event;
    if (event.nativeEvent.isComposing || SKIPPED_KEYS.has(key)) return;
    const shortcut = event.ctrlKey || event.metaKey;
    // Let this browser paste so the clipboard text can be forwarded.
    if (shortcut && key.toLowerCase() === "v") return;
    event.preventDefault();
    if (key.length === 1 && (!shortcut || event.getModifierState("AltGraph"))) {
      send({ type: "type", text: key });
    } else {
      send({ type: "press", key: keyCombo(event) });
    }
  }

  const onQidian = sourceHost(currentUrl) === "qidian.com";
  const blank = !!state && !currentUrl;

  return (
    <div className="flex h-[calc(100dvh-3rem)] flex-col md:h-dvh">
      <header className="flex h-12 shrink-0 items-center gap-1 border-b bg-background px-2">
        <Button type="button" variant="ghost" size="icon" title="Back" aria-label="Back" onClick={() => send({ type: "back" })}>
          <ArrowLeft />
        </Button>
        <Button type="button" variant="ghost" size="icon" title="Forward" aria-label="Forward" onClick={() => send({ type: "forward" })}>
          <ArrowRight />
        </Button>
        <Button type="button" variant="ghost" size="icon" title="Reload" aria-label="Reload" onClick={() => send({ type: "reload" })}>
          <RotateCw />
        </Button>
        <form onSubmit={go} className="mx-1 min-w-0 flex-1">
          <Input
            value={address}
            onChange={(event) => setAddress(event.target.value)}
            onFocus={(event) => {
              setEditingAddress(true);
              event.target.select();
            }}
            onBlur={() => setEditingAddress(false)}
            placeholder="Enter a web address"
            aria-label="Web address"
            inputMode="url"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            title={state?.title || undefined}
          />
        </form>
        {onQidian && state?.qidian_logged_in && (
          <span className="hidden shrink-0 items-center gap-1 rounded-full bg-success/15 px-2 py-0.5 text-xs font-medium text-success sm:inline-flex">
            <CircleCheck className="size-3.5" />
            Qidian login saved
          </span>
        )}
        {state && state.tabs > 1 && (
          <Button type="button" variant="outline" size="sm" onClick={() => send({ type: "close_tab" })} title="Close this tab and return to the previous one">
            <X />
            Close tab
            <span className="tabular-nums text-muted-foreground">{state.tabs}</span>
          </Button>
        )}
      </header>

      <div
        ref={stageRef}
        tabIndex={0}
        aria-label="Web page"
        className="relative min-h-0 flex-1 touch-none overflow-hidden bg-muted/40 outline-none select-none"
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={() => (touch.current = null)}
        onContextMenu={(event) => event.preventDefault()}
        onKeyDown={handleKeyDown}
        onPaste={(event) => {
          const text = event.clipboardData.getData("text");
          if (!text) return;
          event.preventDefault();
          send({ type: "text", text });
        }}
      >
        {frame && <img ref={imageRef} src={frame} alt="" draggable={false} className="absolute left-0 top-0 max-w-none" />}

        {!frame && (
          <div className="absolute inset-0 grid place-items-center p-6 text-center text-sm text-muted-foreground">
            {frameError ? (
              <div className="grid max-w-sm justify-items-center gap-2">
                <p className="text-destructive">{frameError}</p>
                <p className="flex items-center gap-1.5 text-xs">
                  <Loader2 className="size-3.5 animate-spin" />
                  Retrying…
                </p>
              </div>
            ) : (
              <p className="flex items-center gap-2">
                <Loader2 className="size-4 animate-spin" />
                Starting browser…
              </p>
            )}
          </div>
        )}

        {frame && frameError && (
          <div className="absolute inset-x-0 top-0 flex items-center justify-center gap-2 bg-destructive/90 px-3 py-1.5 text-xs text-white">
            <Loader2 className="size-3.5 animate-spin" />
            Lost the browser: {frameError} Retrying…
          </div>
        )}

        {frame && blank && (
          <div className="absolute inset-0 grid place-items-center bg-background p-6" onPointerDown={(event) => event.stopPropagation()}>
            <div className="grid max-w-sm justify-items-center gap-3 text-center">
              <div className="grid size-10 place-items-center rounded-lg border bg-muted/50 text-muted-foreground">
                <Globe className="size-5" />
              </div>
              <h2 className="text-sm font-medium">Browse from the server</h2>
              <p className="text-sm text-muted-foreground">
                Pages open in a browser running on the server, so sign-ins stay saved between sessions. Logging in to
                Qidian here also lets Qidian downloads use your account.
              </p>
              <Button type="button" size="sm" onClick={() => send({ type: "goto", url: QIDIAN_URL })}>
                Open Qidian
              </Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
