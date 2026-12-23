"use client";

import type { ModelGroupBy } from "@/lib/types";

interface ModelGroupByToggleProps {
  name: string;
  value: ModelGroupBy;
  onChange: (value: ModelGroupBy) => void;
}

export default function ModelGroupByToggle({
  name,
  value,
  onChange,
}: ModelGroupByToggleProps) {
  return (
    <fieldset className="flex items-center gap-3 text-xs text-zinc-600">
      <legend className="sr-only">Group by model</legend>
      <span className="text-zinc-400">Group by:</span>
      <label className="flex items-center gap-1 cursor-pointer">
        <input
          type="radio"
          name={name}
          value="model_out"
          checked={value === "model_out"}
          onChange={() => onChange("model_out")}
          className="accent-zinc-900"
        />
        Model (out)
      </label>
      <label className="flex items-center gap-1 cursor-pointer">
        <input
          type="radio"
          name={name}
          value="model_in"
          checked={value === "model_in"}
          onChange={() => onChange("model_in")}
          className="accent-zinc-900"
        />
        Model (in)
      </label>
    </fieldset>
  );
}
