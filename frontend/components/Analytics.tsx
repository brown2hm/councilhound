import Script from "next/script";

// Cloudflare Web Analytics: free, cookieless, no consent banner needed.
// The token is public (it ships in every page), so it is a build arg in
// fly.toml rather than a secret. Unset (local dev, previews) → no beacon.
const TOKEN = process.env.NEXT_PUBLIC_CF_ANALYTICS_TOKEN;

export default function Analytics() {
  if (!TOKEN) return null;
  return (
    <Script
      src="https://static.cloudflareinsights.com/beacon.min.js"
      strategy="afterInteractive"
      data-cf-beacon={JSON.stringify({ token: TOKEN })}
    />
  );
}
