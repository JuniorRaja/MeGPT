"use client";

export type ChatMode = "natural" | "professional" | "chill" | "flirty";

// The flirty mode stays in the API but is hidden from visitors unless
// NEXT_PUBLIC_SHOW_FLIRTY_MODE=true at build time, since the site is shown to recruiters.
const SHOW_FLIRTY = process.env.NEXT_PUBLIC_SHOW_FLIRTY_MODE === "true";

const MODES: { id: ChatMode; label: string }[] = [
  { id: "natural", label: "Natural" },
  { id: "professional", label: "Professional" },
  { id: "chill", label: "Chill" },
  ...(SHOW_FLIRTY ? [{ id: "flirty" as ChatMode, label: "Flirty" }] : []),
];

interface Props {
  value: ChatMode;
  onChange: (mode: ChatMode) => void;
}

export function ModeSelector({ value, onChange }: Props) {
  return (
    <div className="flex items-center gap-1 px-5 pt-3 pb-1">
      {MODES.map((m) => (
        <button
          key={m.id}
          onClick={() => onChange(m.id)}
          className="px-2.5 py-1 rounded-lg text-xs font-medium transition-all duration-150 select-none"
          style={{
            background: value === m.id ? "var(--accent)" : "var(--hover-bg)",
            color: value === m.id ? "#fff" : "var(--text-muted)",
            border: `1px solid ${value === m.id ? "var(--accent)" : "var(--border)"}`,
          }}
        >
          {m.label}
        </button>
      ))}
    </div>
  );
}
