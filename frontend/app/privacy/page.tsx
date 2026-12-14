import Link from "next/link";
import { getJurisdiction } from "@/lib/jurisdiction";

export const metadata = {
  title: "Privacy",
  description: "What CouncilHound keeps about you, and how to delete it.",
};

export default async function PrivacyPage() {
  const j = await getJurisdiction();
  return (
    <div className="mx-auto max-w-[720px] px-4 pb-16 pt-10 sm:px-8">
      <h1 className="font-display mb-6 text-[32px] font-medium tracking-[-0.4px]">Privacy</h1>
      <div className="space-y-5 text-[15px] leading-relaxed text-body [&_h2]:mt-8 [&_h2]:text-lg [&_h2]:font-semibold [&_h2]:text-ink">
        <p>
          CouncilHound is a free guide to public meetings in {j.identity.short_name}. You can read everything on it
          without an account. Here is what we keep if you use more than that.
        </p>

        <h2>If you sign in</h2>
        <ul className="list-disc space-y-1.5 pl-5">
          <li>Your email address, and when you signed in. If you use Google, Google&apos;s ID for your account (not your name, photo or contacts).</li>
          <li>
            Your neighborhood, only if you set one: a point rounded to about a kilometer, a name you give it, and the
            district it falls in. We look up the address you type to find the point, then throw the address away.
          </li>
          <li>The interests you pick.</li>
        </ul>
        <p>Signing in sets one cookie that keeps you signed in. It is not used for anything else.</p>

        <h2>Follows</h2>
        <p>
          When you follow something we keep your email and what you follow, so we can send you updates. Every email has
          an unfollow link.
        </p>

        <h2>Asking the hound</h2>
        <p>
          We count how many questions each visitor asks a day, to keep the service free and fair. For visitors who
          aren&apos;t signed in we store a scrambled version of the internet address that changes every day, never the
          address itself. Your questions are sent to Anthropic&apos;s Claude to write the answer; we don&apos;t
          save the questions with your account. A Cloudflare check may run to confirm you&apos;re a person.
        </p>

        <h2>What we never do</h2>
        <p>We don&apos;t sell or share your information, show ads, or track you across other sites.</p>

        <h2>Deleting it</h2>
        <p>
          On your{" "}
          <Link href="/account" className="font-semibold underline underline-offset-2 hover:text-ink">
            account page
          </Link>
          , &ldquo;Delete account&rdquo; removes your account, your neighborhood and interests, and every follow sent to
          your email, right away.
        </p>
      </div>
    </div>
  );
}
