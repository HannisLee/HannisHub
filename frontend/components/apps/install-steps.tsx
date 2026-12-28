import type { MobilePlatform } from "../../lib/pwa";

/** 把当前页面添加到主屏幕的操作步骤 */
export function InstallSteps({ platform }: { platform: Exclude<MobilePlatform, "desktop"> }) {
  if (platform === "ios") {
    return (
      <ol className="install-steps">
        <li>用 Safari 打开终端 App 页面</li>
        <li>点「分享」按钮（新版 Safari 可能收在「⋯」里）</li>
        <li>选「添加到主屏幕」，再点「添加」</li>
      </ol>
    );
  }
  return (
    <ol className="install-steps">
      <li>用 Chrome 打开终端 App 页面</li>
      <li>点右上角「⋮」</li>
      <li>选「添加到主屏幕」或「安装应用」</li>
    </ol>
  );
}
