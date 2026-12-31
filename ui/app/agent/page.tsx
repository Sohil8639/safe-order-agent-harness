import { CatalogPanel } from "@/components/agent/CatalogPanel";
import { OrderAgentChat } from "@/components/agent/OrderAgentChat";

export default function AgentPage() {
  return (
    <main className="mx-auto max-w-[1400px] space-y-4 p-4 sm:p-6">
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold text-slate-100">Safe Order Agent</h1>
        <p className="text-sm text-slate-500">
          Live activity, role-based guards, human approval for large refunds.
        </p>
      </header>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
        <OrderAgentChat apiBaseUrl="/api/agent" userId="user_1" userRole="support_agent" />
        <div className="hidden lg:block">
          <CatalogPanel apiBaseUrl="/api/agent" />
        </div>
      </div>
    </main>
  );
}
