// GRO-1298: environment section and mount editor in the main configuration form.
import { vi } from "vitest";
import { ConfigurationForm } from "../ConfigurationForm";
import { environmentSuite } from "./column-form-environment-suite";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }),
}));

environmentSuite("main", (existing, draft, onProjectUpdated = vi.fn()) => (
  <ConfigurationForm
    workspaceId="ws-1"
    project={draft}
    existing={existing}
    onCancel={vi.fn()}
    onSaved={vi.fn()}
    onProjectUpdated={onProjectUpdated}
  />
));
