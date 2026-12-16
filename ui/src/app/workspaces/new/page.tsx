"use client";

import { useState, useEffect } from "react";
import { useRouter } from "next/navigation";
import { setMemberName as persistMemberName } from "@/lib/member-identity";
import { useMemberName } from "@/lib/use-member-name";

interface Template {
  id: string;
  name: string;
  description?: string;
}

export default function NewWorkspacePage() {
  const router = useRouter();

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [templateId, setTemplateId] = useState("");
  // null = the user has not typed yet, so the field follows the stored name.
  const storedMemberName = useMemberName();
  const [memberDraft, setMemberName] = useState<string | null>(null);
  const memberName = memberDraft ?? storedMemberName;
  const [templates, setTemplates] = useState<Template[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Fetch available templates
  useEffect(() => {
    fetch("/api/templates")
      .then((res) => res.ok ? res.json() : [])
      .then((data: Template[]) => setTemplates(data))
      .catch(() => setTemplates([]));
  }, []);

  async function handleSubmit(e: React.SyntheticEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!name.trim()) {
      setError("Workspace name is required.");
      return;
    }
    if (!memberName.trim()) {
      setError("Please enter your name — it is recorded as the workspace owner.");
      return;
    }

    // Persist member name for future use
    persistMemberName(memberName);

    setSubmitting(true);
    setError(null);

    try {
      const res = await fetch("/api/workspaces", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Micro-Eval-Member": memberName.trim(),
        },
        body: JSON.stringify({
          name: name.trim(),
          description: description.trim() || undefined,
          template_id: templateId || undefined,
          owner: memberName.trim(),
        }),
      });

      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        const rawError = typeof body.error === "string" ? body.error : "";
        const message =
          res.status === 400 && rawError.toLowerCase().includes("x-micro-eval-member")
            ? "Please enter your name first."
            : rawError || `Server returned ${res.status}`;
        throw new Error(message);
      }

      const workspace = await res.json();
      router.push(`/workspace/${workspace.workspace_id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create workspace.");
      setSubmitting(false);
    }
  }

  return (
    <div className="max-w-lg">
      <h2 className="text-xl font-semibold mb-6">New Workspace</h2>

      <form onSubmit={handleSubmit} className="space-y-5">
        <div>
          <label htmlFor="name" className="block text-sm font-medium text-neutral-300 mb-1.5">
            Name <span className="text-red-400">*</span>
          </label>
          <input
            id="name"
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. my-agent-eval"
            className="w-full rounded border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-100 placeholder-neutral-600 focus:border-blue-500 focus:outline-none"
            required
          />
        </div>

        <div>
          <label htmlFor="description" className="block text-sm font-medium text-neutral-300 mb-1.5">
            Description
          </label>
          <textarea
            id="description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="What is this workspace for?"
            rows={3}
            className="w-full rounded border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-100 placeholder-neutral-600 focus:border-blue-500 focus:outline-none resize-none"
          />
        </div>

        {templates.length > 0 && (
          <div>
            <label htmlFor="template" className="block text-sm font-medium text-neutral-300 mb-1.5">
              Template
            </label>
            <select
              id="template"
              value={templateId}
              onChange={(e) => setTemplateId(e.target.value)}
              className="w-full rounded border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-100 focus:border-blue-500 focus:outline-none"
            >
              <option value="">No template (blank workspace)</option>
              {templates.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </div>
        )}

        <div>
          <label htmlFor="member-name" className="block text-sm font-medium text-neutral-300 mb-1.5">
            Your name <span className="text-red-400">*</span>
          </label>
          <input
            id="member-name"
            type="text"
            value={memberName}
            onChange={(e) => setMemberName(e.target.value)}
            placeholder="e.g. alice"
            className="w-full rounded border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-100 placeholder-neutral-600 focus:border-blue-500 focus:outline-none"
            required
          />
          <p className="mt-1 text-xs text-neutral-500">Stored locally and used as workspace owner.</p>
        </div>

        {error && (
          <p className="rounded border border-red-900/60 bg-red-950/30 px-3 py-2 text-sm text-red-300">
            {error}
          </p>
        )}

        <div className="flex items-center gap-3 pt-2">
          <button
            type="submit"
            disabled={submitting}
            className="rounded bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-500 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {submitting ? "Creating…" : "Create Workspace"}
          </button>
          <a
            href="/workspaces"
            className="text-sm text-neutral-400 hover:text-neutral-200 transition-colors"
          >
            Cancel
          </a>
        </div>
      </form>
    </div>
  );
}
