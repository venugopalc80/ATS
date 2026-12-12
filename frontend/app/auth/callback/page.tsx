"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { supabase } from "@/lib/supabase";

function safeNext(value: string | null) {
  return value && value.startsWith("/") && !value.startsWith("//") ? value : "/dashboard";
}

export default function AuthCallbackPage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [message, setMessage] = useState("Confirming your email address…");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;

    async function completeAuthentication() {
      const next = safeNext(searchParams.get("next"));
      const authError = searchParams.get("error_description") || searchParams.get("error");
      const code = searchParams.get("code");

      if (authError) {
        if (!active) return;
        setFailed(true);
        setMessage(authError.replaceAll("+", " "));
        return;
      }

      try {
        if (code) {
          const { error } = await supabase.auth.exchangeCodeForSession(code);
          if (error) throw error;
        }

        const { data, error } = await supabase.auth.getSession();
        if (error) throw error;
        if (!data.session) {
          throw new Error("The confirmation link is invalid or has expired. Request a new confirmation email and open the latest link.");
        }

        if (active) {
          setMessage("Email confirmed. Opening your AQERITH workspace…");
          router.replace(next);
        }
      } catch (cause) {
        if (!active) return;
        setFailed(true);
        setMessage(cause instanceof Error ? cause.message : "We couldn't confirm your email. Please request a new link.");
      }
    }

    void completeAuthentication();
    return () => { active = false; };
  }, [router, searchParams]);

  return (
    <main className="auth-page">
      <section className="auth-card" aria-live="polite">
        <div className="auth-brand-wordmark">AQERITH</div>
        <h1>{failed ? "Confirmation unsuccessful" : "Verifying your email"}</h1>
        <p className={failed ? "dashboard-error" : "subtitle"}>{message}</p>
        {failed && (
          <p className="auth-recovery-actions">
            <Link className="btn primary" href="/login">Return to sign in</Link>
          </p>
        )}
      </section>
    </main>
  );
}
