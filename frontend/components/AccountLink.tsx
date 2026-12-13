"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { getMe } from "@/lib/account";

/** "Sign in", or "Account" once signed in. Asks the API on each page change,
 * since signing in happens on the API's host and comes back by redirect. */
export default function AccountLink({ mobile = false }: { mobile?: boolean }) {
  const pathname = usePathname();
  const [signedIn, setSignedIn] = useState<boolean | null>(null);

  useEffect(() => {
    let gone = false;
    getMe()
      .then((me) => !gone && setSignedIn(me.signed_in))
      .catch(() => !gone && setSignedIn(false));
    return () => {
      gone = true;
    };
  }, [pathname]);

  const active = pathname.startsWith("/account");
  const label = signedIn ? "Account" : "Sign in";
  const tone = active ? "bg-card text-ink" : "text-muted hover:text-ink";
  if (mobile)
    return (
      <Link href="/account" className={`block rounded-xl px-4 py-3 text-[15px] font-medium ${tone}`}>
        {label}
      </Link>
    );
  // the desktop header is full below xl, so there it is an icon
  return (
    <Link
      href="/account"
      aria-label={label}
      title={label}
      className={`flex shrink-0 items-center whitespace-nowrap rounded-full text-sm font-medium ${tone} h-9 w-9 justify-center min-[1440px]:h-auto min-[1440px]:w-auto min-[1440px]:px-3.5 min-[1440px]:py-2`}
    >
      <svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true" className="min-[1440px]:hidden">
        <circle cx="10" cy="7" r="3.5" fill="none" stroke="currentColor" strokeWidth="1.6" />
        <path d="M3.5 17c.8-3.2 3.4-5 6.5-5s5.7 1.8 6.5 5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
      </svg>
      <span className="hidden min-[1440px]:inline">{label}</span>
    </Link>
  );
}
