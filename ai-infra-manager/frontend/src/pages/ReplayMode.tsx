import { ReplayTransport } from "@/components/AppShell";
import { Empty, Table } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { useData } from "@/lib/data";

export default function ReplayMode() {
  const d = useData();
  const r = d.replay;
  return (
    <div className="space-y-4">
      {d.source !== "replay" && (
        <Card>
          <CardContent className="flex items-center justify-between text-sm">
            The dashboard is showing live data. <Button onClick={() => d.setSource("replay")}>Switch to replay</Button>
          </CardContent>
        </Card>
      )}
      <Card>
        <CardContent>
          <ReplayTransport />
        </CardContent>
      </Card>
      {!r.sessions.length ? (
        <Empty>No recorded runs.</Empty>
      ) : (
        <Table
          head={["Start (UTC)", "End", "Passes", "Actions", "Policy", "Mode", ""]}
          rows={r.sessions.map((s) => [
            <span className="mono">{s.start.slice(0, 19).replace("T", " ")}</span>,
            <span className="mono">{s.end.slice(11, 19)}</span>,
            s.passes,
            s.actions,
            s.policies.join(", "),
            s.modes.join(", "),
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                d.setSource("replay");
                r.choose(s);
              }}
            >
              Load
            </Button>,
          ])}
        />
      )}
    </div>
  );
}
