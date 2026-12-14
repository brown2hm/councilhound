// Accounts, from the browser: every call carries the sign-in cookie, which
// lives on the API's host (see api/app/accounts.py).
import { PUBLIC_API_URL } from "@/lib/api";

export type AuthConfig = {
  email: boolean;
  google: boolean;
  turnstile_site_key: string | null;
  ask: { anon_per_day: number; user_per_day: number };
  districts: boolean;
};

export type Follow = {
  id: number;
  kind: string;
  name: string;
  link: string | null;
  confirmed: boolean;
  unfollow_url: string;
};

export type AskCount = { used: number; limit: number };

export type Me =
  | { signed_in: false; ask: AskCount }
  | {
      signed_in: true;
      email: string;
      google: boolean;
      created_at: string | null;
      area: { lat: number; lng: number; label: string | null } | null;
      district: string | null;
      interests: string[];
      follows: Follow[];
      ask: AskCount;
    };

export type SignedIn = Extract<Me, { signed_in: true }>;

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const resp = await fetch(`${PUBLIC_API_URL}${path}`, {
    ...init,
    credentials: "include",
    headers: { ...(init.body ? { "Content-Type": "application/json" } : {}), ...(init.headers ?? {}) },
  });
  if (!resp.ok) {
    let detail: unknown = "";
    try {
      detail = (await resp.json()).detail;
    } catch {}
    const message =
      typeof detail === "string" ? detail : (detail as { message?: string })?.message ?? `Error ${resp.status}`;
    throw new Error(message);
  }
  return resp.json() as Promise<T>;
}

export const authConfig = () => call<AuthConfig>("/auth/config");
export const getMe = () => call<Me>("/auth/me");
export const updateMe = (body: { area?: { lat: number; lng: number; label?: string | null } | null; interests?: string[] }) =>
  call<SignedIn>("/auth/me", { method: "PATCH", body: JSON.stringify(body) });
export const signOut = () => call<{ signed_in: false }>("/auth/logout", { method: "POST" });
export const deleteAccount = () => call<{ deleted: true }>("/auth/me", { method: "DELETE" });
export const emailLink = (email: string, next: string, turnstile_token: string | null) =>
  call<{ status: "sent" | "email-unavailable" }>("/auth/email", {
    method: "POST",
    body: JSON.stringify({ email, next, turnstile_token }),
  });
export const googleStartUrl = (next: string) => `${PUBLIC_API_URL}/auth/google/start?next=${encodeURIComponent(next)}`;

// themes a person can pick; free strings on the API side, so this list can grow
export const INTERESTS = [
  "Housing",
  "New development",
  "Transportation and traffic",
  "Schools",
  "Budget and taxes",
  "Parks and trails",
  "Public safety",
  "Environment",
  "Small business",
];
