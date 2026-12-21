import { AppShell } from "../../components/layout/app-shell";

export default function DesktopPage() {
  return (
    <AppShell contentClassName="remote-browser-page">
      <iframe
        className="remote-browser-frame"
        title="服务器远程桌面"
        src="/desktop/session/"
        allow="clipboard-read; clipboard-write; fullscreen; autoplay; microphone"
      />
    </AppShell>
  );
}
