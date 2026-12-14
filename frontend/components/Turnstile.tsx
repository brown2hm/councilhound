"use client";

// Cloudflare Turnstile, the invisible "are you a person" check. Most visitors
// never see it; a suspicious one gets a one-click box. With no site key
// configured (local dev) getToken() resolves to null and the API skips the
// check too.
import { useCallback, useEffect, useRef, useState } from "react";

type TurnstileApi = {
  render: (el: HTMLElement, opts: Record<string, unknown>) => string;
  execute: (id: string) => void;
  reset: (id: string) => void;
};

declare global {
  interface Window {
    turnstile?: TurnstileApi;
  }
}

const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
let loading: Promise<void> | null = null;

function loadScript(): Promise<void> {
  if (window.turnstile) return Promise.resolve();
  loading ??= new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = SCRIPT;
    s.async = true;
    s.onload = () => resolve();
    s.onerror = () => {
      loading = null;
      reject(new Error("The person check couldn't load. Check your connection and try again."));
    };
    document.head.appendChild(s);
  });
  return loading;
}

/** Returns [needsClick, getToken]. needsClick is true while Cloudflare is
 * showing its box and waiting on a tick, so the page can point to it. Each token is good for one
 * request, so getToken runs a fresh check every time. The widget lives in
 * its own box outside the page's tree, so the page can re-render freely
 * around it. It stays out of sight until Cloudflare wants a click; then it
 * comes up as a labelled card in the middle of the window, where it can't
 * be missed or sit on top of the footer. */

const HIDDEN = "position:fixed;left:50%;bottom:16px;transform:translateX(-50%);z-index:50";
const SHOWN =
  "position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);z-index:50;" +
  "background:#fff;border:1px solid rgba(0,0,0,.15);border-radius:12px;padding:16px 18px;" +
  "box-shadow:0 12px 40px rgba(0,0,0,.25);max-width:calc(100vw - 24px)";

export function useTurnstile(siteKey: string | null | undefined) {
  const card = useRef<HTMLDivElement | null>(null);
  const box = useRef<HTMLDivElement | null>(null);
  const widget = useRef<string | null>(null);
  const waiting = useRef<((token: string | null, err?: Error) => void) | null>(null);
  const [needsClick, setNeedsClick] = useState(false);

  useEffect(() => {
    if (!siteKey) return;
    let gone = false;
    if (!box.current) {
      // an outer card (restyled when a click is needed) around the element
      // Cloudflare renders into, which is never moved or re-created
      const el = document.createElement("div");
      el.style.cssText = HIDDEN;
      const label = document.createElement("p");
      label.textContent = "One quick check: confirm you're a person.";
      label.style.cssText = "display:none;margin:0 0 10px;font-size:14px;font-weight:600;color:#1f2a24";
      const inner = document.createElement("div");
      el.append(label, inner);
      document.body.appendChild(el);
      card.current = el;
      box.current = inner;
    }
    loadScript()
      .then(() => {
        if (gone || !box.current || !window.turnstile || widget.current) return;
        widget.current = window.turnstile.render(box.current, {
          sitekey: siteKey,
          execution: "execute",
          appearance: "interaction-only",
          callback: (token: string) => {
            setNeedsClick(false);
            waiting.current?.(token);
          },
          "error-callback": () => {
            setNeedsClick(false);
            waiting.current?.(null, new Error("The person check failed. Try again."));
          },
          // interaction-only: these fire when the box appears and goes away
          "before-interactive-callback": () => setNeedsClick(true),
          "after-interactive-callback": () => setNeedsClick(false),
          "expired-callback": () => widget.current && window.turnstile?.reset(widget.current),
        });
      })
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, [siteKey]);

  // bring the card to the middle of the window while a click is wanted
  useEffect(() => {
    const el = card.current;
    if (!el) return;
    el.style.cssText = needsClick ? SHOWN : HIDDEN;
    el.setAttribute("role", needsClick ? "dialog" : "presentation");
    if (needsClick) el.setAttribute("aria-label", "Confirm you're a person");
    else el.removeAttribute("aria-label");
    const label = el.firstElementChild as HTMLElement | null;
    if (label) label.style.display = needsClick ? "block" : "none";
  }, [needsClick]);

  useEffect(
    () => () => {
      card.current?.remove();
      card.current = null;
      box.current = null;
      widget.current = null;
    },
    [],
  );

  const getToken = useCallback(async (): Promise<string | null> => {
    if (!siteKey) return null;
    await loadScript();
    // the widget renders once the script is in; give it a moment
    for (let i = 0; i < 50 && !widget.current; i++) await new Promise((r) => setTimeout(r, 100));
    const id = widget.current;
    if (!id || !window.turnstile) throw new Error("The person check couldn't start. Reload the page and try again.");
    window.turnstile.reset(id);
    return new Promise((resolve, reject) => {
      waiting.current = (token, err) => {
        waiting.current = null;
        setNeedsClick(false);
        if (err || !token) reject(err ?? new Error("The person check failed. Try again."));
        else resolve(token);
      };
      window.turnstile!.execute(id);
    });
  }, [siteKey]);

  return [needsClick, getToken] as const;
}
