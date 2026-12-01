import { useId, useRef } from "react";

export function Tabs({
  tabs,
  value,
  onChange,
  label,
  panelId,
}: {
  tabs: { id: string; label: string }[];
  value: string;
  onChange: (id: string) => void;
  label: string;
  panelId?: string;
}) {
  const generatedId = useId(),
    refs = useRef<(HTMLButtonElement | null)[]>([]);
  const id = panelId || generatedId;
  return (
    <div className="tabs" role="tablist" aria-label={label}>
      {tabs.map((tab, index) => (
        <button
          type="button"
          key={tab.id}
          role="tab"
          aria-selected={value === tab.id}
          aria-controls={panelId}
          id={`${id}-tab-${tab.id}`}
          tabIndex={value === tab.id ? 0 : -1}
          ref={(element) => {
            refs.current[index] = element;
          }}
          className={value === tab.id ? "selected" : ""}
          onClick={() => onChange(tab.id)}
          onKeyDown={(event) => {
            let next: number;
            if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
            else if (event.key === "ArrowLeft")
              next = (index + tabs.length - 1) % tabs.length;
            else if (event.key === "Home") next = 0;
            else if (event.key === "End") next = tabs.length - 1;
            else return;
            event.preventDefault();
            onChange(tabs[next].id);
            refs.current[next]?.focus();
          }}
        >
          {tab.label}
        </button>
      ))}
    </div>
  );
}
