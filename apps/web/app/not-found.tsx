import { Compass } from "lucide-react";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { ButtonLink } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/Feedback";

export default function NotFound() {
  return (
    <ConsoleShell>
      <Card>
        <EmptyState
          icon={<Compass className="h-8 w-8" />}
          heading="h1"
          title="Page not found"
          description="The address may be wrong, or the page may have moved."
          action={
            <ButtonLink href="/" variant="primary">
              Go to dashboard
            </ButtonLink>
          }
        />
      </Card>
    </ConsoleShell>
  );
}
