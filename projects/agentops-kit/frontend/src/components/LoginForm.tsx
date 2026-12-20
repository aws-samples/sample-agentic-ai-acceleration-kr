import { useState, FormEvent } from "react";
import { completeNewPassword, signIn } from "../auth";

interface Props {
  onSuccess: () => Promise<void>;
}

export default function LoginForm({ onSuccess }: Props) {
  const [username, setUsername] = useState("");
  const [requiredAttributes, setRequiredAttributes] = useState<string[] | null>(null);
  const [attributes, setAttributes] = useState<Record<string, string>>({});
  const needsNewPassword = requiredAttributes !== null;
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const result = needsNewPassword
        ? await completeNewPassword(password, attributes)
        : await signIn(username.trim(), password);
      if (result.isSignedIn) {
        await onSuccess();
      } else if (result.nextStep.signInStep === "CONFIRM_SIGN_IN_WITH_NEW_PASSWORD_REQUIRED") {
        setRequiredAttributes(result.nextStep.missingAttributes || []);
        setPassword("");
      } else {
        setError(`Additional sign-in step required: ${result.nextStep.signInStep}`);
      }
    } catch (err: any) {
      const msg = err?.message || "Authentication failed";
      setError(msg);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div style={{
      display: "flex", alignItems: "center", justifyContent: "center",
      height: "100vh", background: "var(--bg-primary, #0a0a0f)",
    }}>
      <form onSubmit={handleSubmit} style={{
        background: "var(--bg-secondary, #1a1a2e)", borderRadius: 12,
        padding: 32, width: 360, boxShadow: "0 4px 24px rgba(0,0,0,0.4)",
      }}>
        <h2 style={{ color: "var(--gray-100, #f0f0f0)", marginBottom: 24, textAlign: "center" }}>
          {needsNewPassword ? "Choose a new password" : "AgentOps Login"}
        </h2>

        {error && (
          <div style={{
            background: "rgba(239,68,68,0.1)", border: "1px solid rgba(239,68,68,0.3)",
            borderRadius: 8, padding: "8px 12px", marginBottom: 16,
            color: "#f87171", fontSize: 13,
          }}>
            {error}
          </div>
        )}

        <label style={{ display: "block", marginBottom: 12 }}>
          <span style={{ color: "var(--gray-400, #999)", fontSize: 12, display: "block", marginBottom: 4 }}>Username or email</span>
          <input
            type="text"
            autoComplete="username"
            value={username}
            readOnly={needsNewPassword}
            onChange={e => setUsername(e.target.value)}
            required
            autoFocus
            style={{
              width: "100%", padding: "10px 12px", borderRadius: 6,
              border: "1px solid var(--gray-700, #333)", background: "var(--bg-primary, #0a0a0f)",
              color: "var(--gray-100, #f0f0f0)", fontSize: 14, outline: "none",
            }}
          />
        </label>

        {requiredAttributes?.map(name => (
          <label key={name} style={{ display: "block", marginBottom: 12 }}>
            {name}
            <input
              type={name === "email" ? "email" : "text"}
              required
              value={attributes[name] || ""}
              onChange={e => setAttributes({ ...attributes, [name]: e.target.value })}
            />
          </label>
        ))}

        <label style={{ display: "block", marginBottom: 20 }}>
          <span style={{ color: "var(--gray-400, #999)", fontSize: 12, display: "block", marginBottom: 4 }}>{needsNewPassword ? "New password" : "Password"}</span>
          <input
            type="password"
            autoComplete={needsNewPassword ? "new-password" : "current-password"}
            value={password}
            onChange={e => setPassword(e.target.value)}
            required
            style={{
              width: "100%", padding: "10px 12px", borderRadius: 6,
              border: "1px solid var(--gray-700, #333)", background: "var(--bg-primary, #0a0a0f)",
              color: "var(--gray-100, #f0f0f0)", fontSize: 14, outline: "none",
            }}
          />
        </label>

        <button
          type="submit"
          disabled={loading}
          style={{
            width: "100%", padding: "10px 0", borderRadius: 6,
            background: loading ? "#555" : "var(--accent, #6366f1)",
            color: "#fff", fontSize: 14, fontWeight: 600,
            border: "none", cursor: loading ? "wait" : "pointer",
          }}
        >
          {loading ? "Signing in..." : needsNewPassword ? "Set password and sign in" : "Sign In"}
        </button>
      </form>
    </div>
  );
}
