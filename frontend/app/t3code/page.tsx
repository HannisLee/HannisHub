import { AppShell } from "../../components/layout/app-shell";

export default function T3CodePage() {
  return (
    <AppShell contentClassName="remote-browser-page">
      <iframe
        className="remote-browser-frame"
        title="T3 Code"
        src="/t3code/proxy/"
        allow="clipboard-read; clipboard-write; fullscreen; microphone"
      />
    </AppShell>
  );
}
