import { useCallback, useEffect, useState } from "react";
import type { ApiClient, BridgeStatusRecord, BridgeSyncOptions, WebhookRecord } from "../../api/client";
import { ErrorAlert } from "../shared/ErrorAlert";

export function IntegrationsScreen({ client }: { client: ApiClient }) {
  const [webhooks, setWebhooks] = useState<WebhookRecord[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [cmlPreview, setCmlPreview] = useState<string | null>(null);

  const [entityType, setEntityType] = useState("demand");
  const [action, setAction] = useState<"CREATE" | "UPDATE" | "DELETE">("CREATE");
  const [url, setUrl] = useState("");
  const [dlqId, setDlqId] = useState("");
  const [dlqStatus, setDlqStatus] = useState<string | null>(null);
  const [updXml, setUpdXml] = useState("");
  const [updImportStatus, setUpdImportStatus] = useState<string | null>(null);
  const [fbsShipments, setFbsShipments] = useState<
    Array<{ id: string; channel_id: string; external_supply_id: string; name: string; status: string }>
  >([]);
  const [fbsChannelId, setFbsChannelId] = useState("");
  const [fbsSupplyId, setFbsSupplyId] = useState("");
  const [fbsName, setFbsName] = useState("");
  const [sgtinOrderId, setSgtinOrderId] = useState("");
  const [sgtinCode, setSgtinCode] = useState("");
  const [fbsStickerZpl, setFbsStickerZpl] = useState<string | null>(null);

  const [bridgeStatus, setBridgeStatus] = useState<BridgeStatusRecord | null>(null);
  const [bridgePeerUrl, setBridgePeerUrl] = useState("");
  const [bridgePairingInput, setBridgePairingInput] = useState("");
  const [generatedPairingCode, setGeneratedPairingCode] = useState<string | null>(null);
  const [bridgeMessage, setBridgeMessage] = useState<string | null>(null);
  const [bridgeBusy, setBridgeBusy] = useState(false);

  const loadAll = useCallback(async () => {
    try {
      const [list, fbs, bStatus] = await Promise.all([
        client.listWebhooks(),
        client.listFbsShipments(),
        client.getBridgeStatus().catch(() => null),
      ]);
      setWebhooks(list);
      setFbsShipments(fbs);
      if (bStatus) {
        setBridgeStatus(bStatus);
        if (bStatus.auto_discovered_peer_url) {
          setBridgePeerUrl((prev) => prev || bStatus.auto_discovered_peer_url || "");
        }
      }
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  useEffect(() => {
    let cancelled = false;
    void Promise.all([
      client.listWebhooks(),
      client.listFbsShipments(),
      client.getBridgeStatus().catch(() => null),
    ])
      .then(([list, fbs, bStatus]) => {
        if (cancelled) return;
        setWebhooks(list);
        setFbsShipments(fbs);
        if (bStatus) {
          setBridgeStatus(bStatus);
          if (bStatus.auto_discovered_peer_url) {
            setBridgePeerUrl((prev) => prev || bStatus.auto_discovered_peer_url || "");
          }
        }
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const handleConnectBridge = async () => {
    setBridgeBusy(true);
    setBridgeMessage(null);
    try {
      const next = await client.connectBridge({
        peer_base_url: bridgePeerUrl.trim() || bridgeStatus?.auto_discovered_peer_url || undefined,
        pairing_code: bridgePairingInput.trim() || undefined,
      });
      setBridgeStatus(next);
      window.dispatchEvent(new CustomEvent("bormosklad:bridge-status-changed", { detail: next }));
      setBridgeMessage("Интеграция с BormoStats подключена");
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBridgeBusy(false);
    }
  };

  const handleGeneratePairingCode = async () => {
    setBridgeBusy(true);
    try {
      const res = await client.generateBridgePairingCode();
      setGeneratedPairingCode(res.pairing_code);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBridgeBusy(false);
    }
  };

  const handleToggleBridgeOption = async (key: keyof BridgeSyncOptions) => {
    if (!bridgeStatus) return;
    const updated: BridgeSyncOptions = {
      ...bridgeStatus.sync_options,
      [key]: !bridgeStatus.sync_options[key],
    };
    try {
      const next = await client.updateBridgeOptions(updated);
      setBridgeStatus(next);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSyncBridgeNow = async () => {
    setBridgeBusy(true);
    setBridgeMessage(null);
    try {
      const summary = await client.syncBridgeNow();
      setBridgeMessage(
        `Синхронизировано: SKU ${summary.linked_skus}, COGS ${summary.cogs_items}, OPEX ${summary.opex_items}`,
      );
      const next = await client.getBridgeStatus().catch(() => null);
      if (next) setBridgeStatus(next);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBridgeBusy(false);
    }
  };

  const handleDisconnectBridge = async () => {
    setBridgeBusy(true);
    setBridgeMessage(null);
    try {
      const next = await client.disconnectBridge();
      setBridgeStatus(next);
      window.dispatchEvent(new CustomEvent("bormosklad:bridge-status-changed", { detail: next }));
      setBridgeMessage("Интеграция отключена (все данные сохранены)");
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBridgeBusy(false);
    }
  };

  const handleCreateWebhook = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!url.trim()) return;
    try {
      await client.createWebhook({ entity_type: entityType, action, url: url.trim() });
      setUrl("");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleReplayDlq = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!dlqId.trim()) return;
    setDlqStatus(null);
    try {
      const res = await client.replayDlq(dlqId.trim());
      setDlqStatus(`Переотправлено: ${res.delivery_id}`);
      setDlqId("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleExportCml = async () => {
    try {
      const res = await client.exportCommerceMl();
      setCmlPreview(res.import_xml);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-4">
      <ErrorAlert message={error} />

      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-base font-semibold text-slate-900">
              Интеграция с BormoStats (Аналитика и Репрайсер)
            </h3>
            <p className="text-xs text-slate-500">
              Двусторонний мост BormoBridge v1: себестоимость FIFO/AVCO, FBO-остатки, реализация и OPEX
            </p>
          </div>
          {bridgeStatus?.connected ? (
            <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-medium text-emerald-800">
              Активно
            </span>
          ) : (
            <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-600">
              Не подключено
            </span>
          )}
        </div>

        {bridgeMessage && <p className="text-xs font-medium text-emerald-700">{bridgeMessage}</p>}

        {!bridgeStatus?.connected ? (
          <div className="space-y-2 text-sm">
            <div className="flex flex-wrap gap-2">
              <input
                aria-label="URL сервера BormoStats"
                value={bridgePeerUrl}
                onChange={(e) => setBridgePeerUrl(e.target.value)}
                placeholder={bridgeStatus?.auto_discovered_peer_url || "http://bormostats:8001"}
                className="min-w-56 flex-1 rounded-lg border border-slate-300 px-2.5 py-1.5"
              />
              <input
                aria-label="Код привязки BormoStats"
                value={bridgePairingInput}
                onChange={(e) => setBridgePairingInput(e.target.value)}
                placeholder="Код привязки (опционально)"
                className="w-56 rounded-lg border border-slate-300 px-2.5 py-1.5"
              />
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={bridgeBusy}
                onClick={() => void handleConnectBridge()}
                className="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                ⚡ Включить интеграцию с BormoStats в 1 клик
              </button>
              <button
                type="button"
                disabled={bridgeBusy}
                onClick={() => void handleGeneratePairingCode()}
                className="rounded-lg border border-slate-300 px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
              >
                Сгенерировать код привязки
              </button>
            </div>
            {generatedPairingCode && (
              <p className="rounded bg-slate-50 p-2 font-mono text-xs text-slate-800">
                Код привязки: {generatedPairingCode}
              </p>
            )}
          </div>
        ) : (
          <div className="space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-4 text-xs text-slate-600">
              <span>
                Сервер: <strong className="text-slate-900">{bridgeStatus.peer_base_url}</strong>
              </span>
              <span>
                Организация: <strong className="text-slate-900">{bridgeStatus.peer_organization_id}</strong>
              </span>
              <span>
                Связанных SKU: <strong className="text-slate-900">{bridgeStatus.linked_skus_count}</strong>
              </span>
              <span>
                FBO-складов: <strong className="text-slate-900">{bridgeStatus.fbo_mirror_warehouses_count}</strong>
              </span>
              {bridgeStatus.peer_base_url && (
                <a
                  href={bridgeStatus.peer_base_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="font-medium text-blue-600 hover:underline"
                >
                  Открыть статистику ↗
                </a>
              )}
            </div>

            <div className="grid gap-2 sm:grid-cols-2 md:grid-cols-3">
              {(
                [
                  ["sync_cogs", "Себестоимость FIFO/AVCO"],
                  ["sync_fbo_stocks", "Зеркало остатков FBO"],
                  ["sync_realization", "Отчёты реализации"],
                  ["sync_opex_expenses", "OPEX расходы в P&L"],
                  ["sync_supply_planning", "Черновики пополнения"],
                  ["sync_pim_catalog", "Обогащение каталога PIM"],
                ] as const
              ).map(([optKey, label]) => (
                <label key={optKey} className="flex items-center gap-2 text-xs text-slate-700">
                  <input
                    type="checkbox"
                    checked={bridgeStatus.sync_options[optKey]}
                    onChange={() => void handleToggleBridgeOption(optKey)}
                  />
                  <span>{label}</span>
                </label>
              ))}
            </div>

            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={bridgeBusy}
                onClick={() => void handleSyncBridgeNow()}
                className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                Синхронизировать сейчас
              </button>
              <button
                type="button"
                disabled={bridgeBusy}
                onClick={() => void handleDisconnectBridge()}
                className="rounded-lg border border-rose-300 px-3 py-1.5 text-sm font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50"
              >
                Отключить интеграцию (без потери данных)
              </button>
            </div>
          </div>
        )}
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <form
          onSubmit={(e) => void handleCreateWebhook(e)}
          className="space-y-2 rounded-xl border border-slate-200 bg-white p-4"
        >
          <h3 className="text-sm font-semibold text-slate-700">Зарегистрировать вебхук</h3>
          <div className="flex flex-wrap gap-2 text-sm">
            <input
              aria-label="Сущность вебхука"
              value={entityType}
              onChange={(e) => setEntityType(e.target.value)}
              className="w-28 rounded-lg border border-slate-300 px-2 py-1.5"
            />
            <select
              aria-label="Событие вебхука"
              value={action}
              onChange={(e) => setAction(e.target.value as "CREATE" | "UPDATE" | "DELETE")}
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            >
              <option value="CREATE">CREATE</option>
              <option value="UPDATE">UPDATE</option>
              <option value="DELETE">DELETE</option>
            </select>
            <input
              aria-label="URL вебхука"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://example.com/hook"
              className="flex-1 rounded-lg border border-slate-300 px-2 py-1.5"
            />
            <button
              type="submit"
              className="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-800"
            >
              Добавить
            </button>
          </div>
        </form>

        <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">DLQ и CommerceML</h3>
          <form onSubmit={(e) => void handleReplayDlq(e)} className="flex gap-2 text-sm">
            <input
              aria-label="UUID записи DLQ"
              value={dlqId}
              onChange={(e) => setDlqId(e.target.value)}
              placeholder="DLQ UUID"
              className="flex-1 rounded-lg border border-slate-300 px-2 py-1.5"
            />
            <button
              type="submit"
              className="rounded-lg border border-slate-300 px-3 py-1.5 font-medium hover:bg-slate-50"
            >
              Повторить DLQ
            </button>
          </form>
          {dlqStatus && <p className="text-xs text-emerald-700">{dlqStatus}</p>}
          <button
            type="button"
            onClick={() => void handleExportCml()}
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
          >
            Экспорт CommerceML
          </button>
        </div>
      </div>

      {cmlPreview && (
        <pre className="max-h-48 overflow-auto rounded-xl border border-slate-200 bg-slate-950 p-3 text-xs text-slate-100">
          {cmlPreview}
        </pre>
      )}

      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-700">
          Вебхуки ({webhooks.length})
        </h3>
        {webhooks.map((w) => (
          <div key={w.id} className="flex justify-between border-t border-slate-100 py-2 text-sm">
            <span>
              {w.entity_type}:{w.action}
            </span>
            <span className="font-mono text-xs text-slate-500">{w.url}</span>
          </div>
        ))}
      </div>

      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="text-sm font-semibold text-slate-700">
          Импорт входящего УПД 5.03 XML (ON_NSCHFDOPPR)
        </h3>
        <textarea
          aria-label="XML УПД 5.03"
          rows={3}
          value={updXml}
          onChange={(e) => setUpdXml(e.target.value)}
          placeholder="Вставьте XML УПД 5.03..."
          className="w-full rounded-lg border border-slate-300 p-2 font-mono text-xs"
        />
        <button
          type="button"
          onClick={() => {
            if (!updXml.trim()) return;
            void client
              .importUpd503Xml(updXml)
              .then((res) =>
                setUpdImportStatus(
                  `Создана приёмка № ${res.doc_number} (${res.lines_count} поз.)`,
                ),
              )
              .catch((err: unknown) =>
                setError(err instanceof Error ? err.message : String(err)),
              );
          }}
          className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
        >
          Импортировать УПД 5.03
        </button>
        {updImportStatus && (
          <p className="text-xs font-medium text-emerald-700">{updImportStatus}</p>
        )}
      </div>

      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="text-sm font-semibold text-slate-700">
          FBS-поставки маркетплейсов ({fbsShipments.length})
        </h3>
        <div className="flex flex-wrap gap-2">
          <input
            aria-label="UUID канала маркетплейса"
            value={fbsChannelId}
            onChange={(e) => setFbsChannelId(e.target.value)}
            placeholder="Channel UUID"
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
          />
          <input
            aria-label="Внешний ID поставки FBS"
            value={fbsSupplyId}
            onChange={(e) => setFbsSupplyId(e.target.value)}
            placeholder="WB-GI-123"
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
          />
          <input
            aria-label="Название поставки FBS"
            value={fbsName}
            onChange={(e) => setFbsName(e.target.value)}
            placeholder="Поставка FBS"
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
          />
          <button
            type="button"
            onClick={() => {
              if (!fbsChannelId.trim() || !fbsSupplyId.trim() || !fbsName.trim()) return;
              void client
                .createFbsShipment({
                  channel_id: fbsChannelId.trim(),
                  external_supply_id: fbsSupplyId.trim(),
                  name: fbsName.trim(),
                })
                .then(() => loadAll())
                .catch((err: unknown) =>
                  setError(err instanceof Error ? err.message : String(err)),
                );
            }}
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white"
          >
            Создать поставку FBS
          </button>
        </div>
        <div className="flex flex-wrap gap-2">
          <input
            aria-label="UUID заказа для SGTIN"
            value={sgtinOrderId}
            onChange={(e) => setSgtinOrderId(e.target.value)}
            placeholder="Order UUID для SGTIN"
            className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
          />
          <input
            aria-label="Код маркировки SGTIN"
            value={sgtinCode}
            onChange={(e) => setSgtinCode(e.target.value)}
            placeholder="010460000000000121..."
            className="flex-1 rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
          />
        </div>
        {fbsShipments.map((s) => (
          <div
            key={s.id}
            className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 py-1.5 text-xs"
          >
            <span>
              {s.name} ({s.external_supply_id})
            </span>
            <div className="flex items-center gap-2">
              <span className="rounded bg-slate-100 px-2 py-0.5 font-mono">{s.status}</span>
              <button
                type="button"
                onClick={() => {
                  if (!sgtinOrderId.trim() || !sgtinCode.trim()) return;
                  void client
                    .bindFbsSgtin(s.id, sgtinOrderId.trim(), [sgtinCode.trim()])
                    .then(() => {
                      setSgtinCode("");
                      return loadAll();
                    })
                    .catch((err: unknown) =>
                      setError(err instanceof Error ? err.message : String(err)),
                    );
                }}
                className="rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-50"
              >
                Привязать SGTIN
              </button>
              <button
                type="button"
                onClick={() =>
                  void client
                    .getFbsStickerZpl(s.id)
                    .then((zpl) => {
                      setFbsStickerZpl(zpl);
                      return loadAll();
                    })
                    .catch((err: unknown) =>
                      setError(err instanceof Error ? err.message : String(err)),
                    )
                }
                className="rounded border border-indigo-300 bg-indigo-50 px-2 py-0.5 text-xs text-indigo-800 hover:bg-indigo-100"
              >
                ZPL-стикер
              </button>
            </div>
          </div>
        ))}
        {fbsStickerZpl && (
          <pre className="max-h-36 overflow-auto rounded-lg bg-slate-950 p-2 text-xs text-slate-100">
            {fbsStickerZpl}
          </pre>
        )}
      </div>
    </div>
  );
}

