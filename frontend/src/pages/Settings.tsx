import { Settings as SettingsIcon } from 'lucide-react';

export default function Settings() {
  return (
    <div className="page-shell">
      <header className="page-header">
        <div className="page-header-left">
          <h1 className="page-title">设置</h1>
          <span className="page-subtitle">系统偏好与平台设置</span>
        </div>
      </header>
      <main className="page-body">
        <section className="coming-soon">
          <SettingsIcon size={40} className="coming-soon-icon" />
          <h2>暂无其他系统设置</h2>
          <p>此页面保留用于后续的系统与通用功能配置。</p>
        </section>
      </main>
    </div>
  );
}
