import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { Loader2, X } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { taraApi } from '../api/taraApi';

export default function CreateProjectDialog({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const titleId = useId();
  const [name, setName] = useState('');
  const [documentName, setDocumentName] = useState('');
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    nameRef.current?.focus();
    return () => dialog?.close();
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (creating) return;
    const projectName = name.trim();
    if (!projectName) {
      setError('请输入项目名称。');
      nameRef.current?.focus();
      return;
    }
    setCreating(true);
    setError('');
    try {
      const result = await taraApi.createRun({
        projectName,
        documentFilename: documentName.trim() || undefined,
      });
      if (!result.runId) throw new Error('后端未返回项目编号');
      onClose();
      navigate('/workspace', { state: { loadRunId: result.runId, startAt: 0 } });
    } catch (err) {
      setError(err instanceof Error ? err.message : '新建项目失败。');
      setCreating(false);
    }
  }

  return (
    <dialog className="modal-content project-create-dialog" ref={dialogRef} aria-labelledby={titleId}
      onCancel={event => { event.preventDefault(); if (!creating) onClose(); }}>
      <form onSubmit={submit} aria-busy={creating}>
        <header className="modal-header">
          <h3 id={titleId}>新建分析项目</h3>
          <button type="button" className="modal-close" aria-label="关闭" disabled={creating} onClick={onClose}>
            <X size={18} />
          </button>
        </header>
        <div className="settings-body">
          <label className="form-group">
            <span className="form-label">项目名称</span>
            <input ref={nameRef} className="form-input" required value={name} disabled={creating}
              placeholder="输入项目名称" onChange={event => setName(event.target.value)} />
          </label>
          <label className="form-group">
            <span className="form-label">关联文档文件名（选填）</span>
            <input className="form-input" value={documentName} disabled={creating}
              placeholder="输入文件名" onChange={event => setDocumentName(event.target.value)} />
          </label>
          {error && <div className="inline-alert" role="alert">{error}</div>}
        </div>
        <div className="modal-actions">
          <button type="button" className="btn-export btn-export--secondary" disabled={creating} onClick={onClose}>取消</button>
          <button type="submit" className="btn-export" disabled={creating || !name.trim()}>
            {creating && <Loader2 size={16} className="spinner-icon" />}
            {creating ? '正在创建…' : '创建项目'}
          </button>
        </div>
      </form>
    </dialog>
  );
}
