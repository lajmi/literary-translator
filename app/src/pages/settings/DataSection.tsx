import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { get, post, put, type Backup, type DataInfo } from "../../api";
import { useToast } from "../../components/Toast";
import { inTauri, pickExportPath, pickFile, pickFolder } from "../../lib/files";
import { bytes, localDateTime } from "../../lib/format";
import { unsavedEdits } from "../../lib/saveQueue";

const KIND: Record<Backup["kind"], string> = {
  daily: "يومية",
  manual: "يدوية",
  "before-restore": "قبل استعادة",
  migration: "قبل ترقية",
};

const UNSAVED = "هناك تعديلات لم تُحفظ بعد. افتح المحرر وانتظر حفظها ثم أعد المحاولة.";

/** The whole library is about to be replaced: refuse while edits are waiting. */
function guarded<T>(run: () => Promise<T>): Promise<T> {
  return unsavedEdits() ? Promise.reject(new Error(UNSAVED)) : run();
}

/** Start again on the home page with nothing cached from the old library. */
function reload() {
  window.location.hash = "#/";
  window.location.reload();
}

type Confirm = { label: string; run: () => void } | null;

export default function DataSection() {
  const qc = useQueryClient();
  const toast = useToast();
  const data = useQuery({ queryKey: ["data"], queryFn: () => get<DataInfo>("/data") });
  const [confirm, setConfirm] = useState<Confirm>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["data"] });

  const backup = useMutation({
    mutationFn: () => post<Backup>("/backups"),
    onSuccess: () => {
      refresh();
      toast({ message: "حُفظت نسخة احتياطية." });
    },
  });
  const restore = useMutation({
    mutationFn: (body: { name?: string; path?: string }) => guarded(() => post("/backups/restore", body)),
    onSuccess: reload,
    onError: () => setConfirm(null),
  });
  const exportAll = useMutation({
    mutationFn: async () => {
      const name = `literary-translator-${new Date().toISOString().slice(0, 10)}.zip`;
      const path = inTauri() ? await pickExportPath(name, "zip") : window.prompt("مسار الملف", `/tmp/${name}`);
      return path ? post<{ path: string; size: number }>("/data/export", { path }) : null;
    },
    onSuccess: (r) => r && toast({ message: `صُدِّرت كل البيانات إلى ${r.path} (${bytes(r.size)})` }),
  });
  const folder = useMutation({
    mutationFn: (path: string) => guarded(() => put("/data/folder", { path })),
    onSuccess: reload,
    onError: () => setConfirm(null),
  });

  const chooseFile = async () => {
    const path = inTauri() ? await pickFile(["zip", "db"], "نسخة احتياطية") : window.prompt("مسار النسخة (.zip أو .db)");
    if (path) setConfirm({ label: `استعادة ${path.split(/[\\/]/).pop()}؟`, run: () => restore.mutate({ path }) });
  };
  const chooseFolder = async () => {
    const path = inTauri() ? await pickFolder() : window.prompt("المجلد");
    if (path) setConfirm({ label: `استعمال المجلد ${path}؟`, run: () => folder.mutate(path) });
  };

  const error = [data, backup, restore, exportAll, folder].map((m) => m.error).find(Boolean);
  const busy = restore.isPending || folder.isPending;
  const d = data.data;
  return (
    <>
      <h2>مجلد البيانات</h2>
      <div className="card model-list">
        <div className="model-row">
          <div className="model-main">
            <span><bdi className="ltr">{d?.folder ?? "…"}</bdi></span>
            <span className="muted" style={{ fontSize: 12.5 }}>المكتبة <bdi className="ltr">{bytes(d?.size)}</bdi></span>
          </div>
          <button className="btn small" onClick={chooseFolder} disabled={busy}>تغيير المجلد…</button>
        </div>
      </div>
      <p className="muted" style={{ fontSize: 13 }}>
        عند التغيير تُنسخ مكتبتك إلى المجلد الجديد وتبقى النسخة القديمة مكانها. وإن كانت في المجلد مكتبة فستُفتح هي.
      </p>

      <h2>النسخ الاحتياطية</h2>
      <p className="muted" style={{ marginTop: 0 }}>
        تُحفظ نسخة كل يوم تلقائيًا (آخر {d?.keep_daily ?? 7})، ونسخة قبل كل ترقية للمكتبة.
      </p>
      <div className="toolbar" style={{ marginBottom: 12 }}>
        <button className="btn primary" onClick={() => backup.mutate()} disabled={backup.isPending || busy}>نسخ احتياطي الآن</button>
        <button className="btn" onClick={chooseFile} disabled={busy}>استعادة من ملف…</button>
        <button className="btn" onClick={() => exportAll.mutate()} disabled={exportAll.isPending}>
          {exportAll.isPending ? "يُصدَّر…" : "تصدير كل البيانات…"}
        </button>
      </div>
      {confirm && (
        <div className="card confirm-card">
          <strong>{confirm.label}</strong>
          <p>تُحفظ المكتبة الحالية أولًا نسخةً احتياطية، ثم يُعاد تحميل التطبيق.</p>
          <div className="toolbar">
            <button className="btn danger" onClick={confirm.run} disabled={busy}>{busy ? "…" : "نعم"}</button>
            <button className="btn" onClick={() => setConfirm(null)} disabled={busy}>إلغاء</button>
          </div>
        </div>
      )}
      {error && <div className="error-box">{error.message}</div>}
      <div className="card" style={{ overflow: "hidden" }}>
        <table className="data">
          <tbody>
            {d?.backups.map((b) => (
              <tr key={b.name}>
                <td>{localDateTime(b.created_at)}</td>
                <td><span className="pill">{KIND[b.kind]}</span></td>
                <td><bdi className="ltr muted">{bytes(b.size)}</bdi></td>
                <td style={{ textAlign: "left" }}>
                  <button
                    className="btn small"
                    disabled={busy}
                    onClick={() => setConfirm({ label: `استعادة نسخة ${localDateTime(b.created_at)}؟`, run: () => restore.mutate({ name: b.name }) })}
                  >
                    استعادة
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {d && !d.backups.length && <div className="empty">لا نسخ بعد.</div>}
      </div>
      <p className="muted" style={{ fontSize: 13 }}>
        للانتقال إلى حاسوب آخر: «تصدير كل البيانات» هنا، ثم «استعادة من ملف» هناك. يحوي الملف المكتبة وصور الصفحات
        وذاكرة كل رواية بصيغة CSV.
      </p>
    </>
  );
}
