"use client";

import { useState } from "react";
import { BrowsePanel } from "./BrowsePanel";
import { CatalogPanel } from "./CatalogPanel";
import { OrderAgentChat } from "./OrderAgentChat";

export function AgentWorkspace() {
  const [refreshKey, setRefreshKey] = useState(0);

  return (
    <div className="grid h-full min-h-0 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(340px,28vw)]">
      <OrderAgentChat apiBaseUrl="/api/agent" userId="user_1" userRole="support_agent" />
      <div className="hidden h-full min-h-0 flex-col gap-4 lg:flex">
        <div className="shrink-0">
          <BrowsePanel apiBaseUrl="/api/agent" onFinished={() => setRefreshKey((k) => k + 1)} />
        </div>
        <CatalogPanel apiBaseUrl="/api/agent" refreshKey={refreshKey} />
      </div>
    </div>
  );
}
