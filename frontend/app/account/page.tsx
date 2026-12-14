"use client";

import Link from "next/link";
import { Suspense, useEffect, useState, type FormEvent } from "react";
import { useSearchParams } from "next/navigation";
import { useTurnstile } from "@/components/Turnstile";
import { PUBLIC_API_URL } from "@/lib/api";
import {
  INTERESTS,
  authConfig,
  deleteAccount,
  emailLink,
  getMe,
  googleStartUrl,
  signOut,
  updateMe,
  type AuthConfig,
  type Me,
  type SignedIn,
} from "@/lib/account";
import { jurisdiction } from "@/lib/jurisdiction";

const input =
  "min-w-0 flex-1 rounded-xl border border-hairline bg-canvas px-4 py-2.5 text-sm outline-none placeholder:text-muted-soft focus:border-ink";
const primary =
  "shrink-0 rounded-xl bg-ink px-4 py-2.5 text-sm font-semibold text-white hover:bg-ink-active disabled:opacity-60";
const secondary =
  "shrink-0 rounded-xl border border-hairline bg-canvas px-4 py-2.5 text-sm font-semibold hover:border-ink disabled:opacity-60";
const card = "rounded-2xl border border-hairline bg-canvas p-5 sm:p-6";

function GoogleButton({ next }: { next: string }) {
  return (
    <a href={googleStartUrl(next)} className={`${secondary} inline-flex w-full items-center justify-center gap-2.5`}>
      <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
        <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
        <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
        <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-7.9l-6.5 5C9.5 39.6 16.2 44 24 44z" />
        <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
      </svg>
      Continue with Google
    </a>
  );
}

function SignInBox({ config, next, failed }: { config: AuthConfig | null; next: string; failed: boolean }) {
  const [email, setEmail] = useState("");
  const [state, setState] = useState<"idle" | "sending" | "sent" | "error">("idle");
  const [message, setMessage] = useState("");
  const [needsClick, getToken] = useTurnstile(config?.turnstile_site_key);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setState("sending");
    try {
      const token = await getToken();
      const r = await emailLink(email.trim(), next, token);
      if (r.status !== "sent") throw new Error("We couldn't send the email just now. Try again in a few minutes.");
      setState("sent");
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Something went wrong.");
      setState("error");
    }
  }

  const perDay = config?.ask;
  return (
    <div className={card}>
      <h2 className="text-lg font-semibold">Sign in</h2>
      <p className="mt-1 text-sm text-body">
        Free, and there&apos;s no password.
        {perDay && (
          <>
            {" "}
            Signed in, you can ask the hound {perDay.user_per_day} questions a day instead of {perDay.anon_per_day}.
          </>
        )}
      </p>
      {failed && <p className="mt-3 text-sm text-tint-rust-text">That sign-in didn&apos;t go through. Try again.</p>}
      {state === "sent" ? (
        <p className="mt-4 rounded-xl bg-soft px-4 py-3 text-sm">
          Check <strong>{email.trim()}</strong> for a sign-in link. It works once and expires in 20 minutes.
        </p>
      ) : (
        <form onSubmit={submit} className="mt-4 flex flex-col gap-2 sm:flex-row">
          <input
            type="email"
            required
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="you@example.com"
            aria-label="Email address"
            className={input}
          />
          <button disabled={state === "sending"} className={primary}>
            {needsClick ? "Confirm in the box" : state === "sending" ? "Sending…" : "Email me a link"}
          </button>
        </form>
      )}
      {state === "error" && <p className="mt-2 text-sm text-tint-rust-text">{message}</p>}
      {config?.google && (
        <>
          <div className="my-4 flex items-center gap-3 text-[12px] text-muted-soft">
            <span className="h-px flex-1 bg-hairline" />
            or
            <span className="h-px flex-1 bg-hairline" />
          </div>
          <GoogleButton next={next} />
        </>
      )}
      <p className="mt-4 text-[12px] text-muted">
        We keep your email and only what you choose to add, like a rough neighborhood.{" "}
        <Link href="/privacy" className="font-semibold underline underline-offset-2 hover:text-ink">
          Privacy
        </Link>
      </p>
    </div>
  );
}

function Neighborhood({ me, config, onSaved }: { me: SignedIn; config: AuthConfig | null; onSaved: (m: SignedIn) => void }) {
  const [address, setAddress] = useState("");
  const [label, setLabel] = useState(me.area?.label ?? "");
  const [state, setState] = useState<"idle" | "saving" | "error">("idle");
  const [message, setMessage] = useState("");

  async function save(lat: number, lng: number) {
    const saved = await updateMe({ area: { lat, lng, label: label.trim() || null } });
    onSaved(saved);
    setAddress("");
    setState("idle");
  }

  async function fromAddress(e: FormEvent) {
    e.preventDefault();
    setState("saving");
    try {
      const resp = await fetch(`${PUBLIC_API_URL}/entities/geocode?q=${encodeURIComponent(address.trim())}`);
      if (resp.status === 404) throw new Error(`We couldn't find that address in ${jurisdiction()?.identity.short_name ?? "the area"}.`);
      if (!resp.ok) throw new Error("The address lookup isn't working right now. Try again later.");
      const hit = (await resp.json()) as { lat: number; lng: number };
      await save(hit.lat, hit.lng);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Something went wrong.");
      setState("error");
    }
  }

  function fromLocation() {
    if (!navigator.geolocation) {
      setMessage("Your browser can't share a location. Type an address instead.");
      setState("error");
      return;
    }
    setState("saving");
    navigator.geolocation.getCurrentPosition(
      (pos) =>
        save(pos.coords.latitude, pos.coords.longitude).catch((err) => {
          setMessage(err instanceof Error ? err.message : "Something went wrong.");
          setState("error");
        }),
      () => {
        setMessage("Location blocked. Type an address instead.");
        setState("error");
      },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 },
    );
  }

  async function clear() {
    setState("saving");
    onSaved(await updateMe({ area: null }));
    setLabel("");
    setState("idle");
  }

  return (
    <section className={card}>
      <h2 className="text-lg font-semibold">Your neighborhood</h2>
      <p className="mt-1 text-sm text-body">
        So we can show you what&apos;s happening near you. We look up the address, then keep only a point rounded to
        about a kilometer{config?.districts ? " and the district it's in" : ""}. The address itself is never saved.
      </p>
      {me.area && (
        <p className="mt-3 text-sm">
          Set to <strong>{me.area.label || "your area"}</strong>
          {me.district && <> · {me.district}</>}
          <span className="text-muted">
            {" "}
            (around {me.area.lat.toFixed(2)}, {me.area.lng.toFixed(2)})
          </span>
          <button type="button" onClick={clear} className="ml-2 text-[13px] font-semibold underline underline-offset-2">
            Clear
          </button>
        </p>
      )}
      <form onSubmit={fromAddress} className="mt-4 space-y-2">
        <input
          value={label}
          onChange={(e) => setLabel(e.target.value)}
          maxLength={80}
          placeholder="A name for it, optional (e.g. Old Town)"
          aria-label="Name for your neighborhood"
          className={`${input} w-full`}
        />
        <div className="flex flex-col gap-2 sm:flex-row">
          <input
            value={address}
            onChange={(e) => setAddress(e.target.value)}
            minLength={3}
            placeholder="A street address near you"
            aria-label="Street address"
            autoComplete="street-address"
            className={input}
          />
          <button disabled={state === "saving" || address.trim().length < 3} className={primary}>
            {state === "saving" ? "Saving…" : me.area ? "Update" : "Save"}
          </button>
          <button type="button" onClick={fromLocation} disabled={state === "saving"} className={secondary}>
            Use my location
          </button>
        </div>
      </form>
      {state === "error" && <p className="mt-2 text-sm text-tint-rust-text">{message}</p>}
    </section>
  );
}

function Interests({ me, onSaved }: { me: SignedIn; onSaved: (m: SignedIn) => void }) {
  const [busy, setBusy] = useState(false);
  async function toggle(i: string) {
    setBusy(true);
    try {
      const next = me.interests.includes(i) ? me.interests.filter((x) => x !== i) : [...me.interests, i];
      onSaved(await updateMe({ interests: next }));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className={card}>
      <h2 className="text-lg font-semibold">What you care about</h2>
      <p className="mt-1 text-sm text-body">Pick any. We&apos;ll use these to put the right things first for you.</p>
      <div className="mt-4 flex flex-wrap gap-2">
        {INTERESTS.map((i) => {
          const on = me.interests.includes(i);
          return (
            <button
              key={i}
              type="button"
              aria-pressed={on}
              disabled={busy}
              onClick={() => toggle(i)}
              className={`rounded-full border px-3.5 py-1.5 text-sm font-medium disabled:opacity-60 ${
                on ? "border-ink bg-ink text-white" : "border-hairline bg-canvas text-body hover:border-ink"
              }`}
            >
              {i}
            </button>
          );
        })}
      </div>
    </section>
  );
}

function Follows({ me }: { me: SignedIn }) {
  return (
    <section className={card}>
      <h2 className="text-lg font-semibold">What you follow</h2>
      {me.follows.length === 0 ? (
        <p className="mt-1 text-sm text-body">
          Nothing yet. Use the Follow button on a project, member or meeting page to get an email when it changes.
        </p>
      ) : (
        <ul className="mt-3 divide-y divide-hairline-soft">
          {me.follows.map((f) => (
            <li key={f.id} className="flex flex-wrap items-baseline justify-between gap-2 py-2.5 text-sm">
              <span>
                {f.link ? (
                  <a href={f.link} className="font-medium underline-offset-2 hover:underline">
                    {f.name}
                  </a>
                ) : (
                  <span className="font-medium">{f.name}</span>
                )}
                {!f.confirmed && <span className="ml-2 text-[12px] text-muted">waiting for you to confirm by email</span>}
              </span>
              <a href={f.unfollow_url} className="text-[13px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
                Unfollow
              </a>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Danger({ me, onGone }: { me: SignedIn; onGone: () => void }) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  return (
    <section className={card}>
      <h2 className="text-lg font-semibold">Delete your account</h2>
      <p className="mt-1 text-sm text-body">
        Removes your account, your neighborhood and interests, and every follow sent to {me.email}. It can&apos;t be
        undone.
      </p>
      {confirming ? (
        <div className="mt-4 flex flex-wrap gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              await deleteAccount();
              onGone();
            }}
            className="rounded-xl bg-tint-rust-text px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-60"
          >
            {busy ? "Deleting…" : "Yes, delete everything"}
          </button>
          <button type="button" onClick={() => setConfirming(false)} className={secondary}>
            Keep my account
          </button>
        </div>
      ) : (
        <button type="button" onClick={() => setConfirming(true)} className={`${secondary} mt-4`}>
          Delete account
        </button>
      )}
    </section>
  );
}

function AccountInner() {
  const params = useSearchParams();
  const next = params.get("next") || "/account";
  const [me, setMe] = useState<Me | null>(null);
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [gone, setGone] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getMe().then(setMe).catch(() => setError("We couldn't reach the server. Try again in a minute."));
    authConfig().then(setConfig).catch(() => {});
  }, []);

  if (error) return <p className="text-sm text-tint-rust-text">{error}</p>;
  if (gone)
    return (
      <div className={card}>
        <h2 className="text-lg font-semibold">Your account is deleted</h2>
        <p className="mt-1 text-sm text-body">Everything tied to it is gone. Thanks for using CouncilHound.</p>
      </div>
    );
  if (!me) return <p className="text-sm text-muted">Loading…</p>;
  if (!me.signed_in) return <SignInBox config={config} next={next} failed={params.get("signin") === "failed"} />;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-body">
          Signed in as <strong>{me.email}</strong>
          {me.google && <span className="text-muted"> (Google)</span>}. You&apos;ve asked {me.ask.used} of{" "}
          {me.ask.limit} questions today.
        </p>
        <button
          type="button"
          onClick={async () => {
            await signOut();
            setMe(await getMe());
          }}
          className={secondary}
        >
          Sign out
        </button>
      </div>
      <Neighborhood me={me} config={config} onSaved={setMe} />
      <Interests me={me} onSaved={setMe} />
      <Follows me={me} />
      <Danger me={me} onGone={() => setGone(true)} />
    </div>
  );
}

export default function AccountPage() {
  return (
    <div className="mx-auto max-w-[680px] px-4 pb-16 pt-10 sm:px-8">
      <h1 className="font-display mb-6 text-[32px] font-medium tracking-[-0.4px]">Your account</h1>
      <Suspense fallback={<p className="text-sm text-muted">Loading…</p>}>
        <AccountInner />
      </Suspense>
    </div>
  );
}
