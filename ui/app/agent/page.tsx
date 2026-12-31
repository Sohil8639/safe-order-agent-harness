import { AgentWorkspace } from "@/components/agent/AgentWorkspace";

export default function AgentPage() {
  return (
    <main className="flex h-dvh flex-col gap-3 overflow-hidden p-3 sm:p-4">
      <header className="flex shrink-0 items-baseline gap-3">
        <h1 className="text-xl font-semibold text-slate-100">Safe Order Agent</h1>
        <p className="text-sm text-slate-500">
          Live activity, role-based guards, human approval for large refunds.
        </p>
      </header>
      <div className="min-h-0 flex-1">
        <AgentWorkspace />
      </div>
    </main>
  );
}
