import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useOutletContext } from "react-router-dom";
import {
  ChevronLeft,
  ChevronRight,
  CalendarDays,
  Settings2,
  Pencil,
  Trash2,
  Plus,
  Save,
  X,
} from "lucide-react";

import {
  getCalendarioConfig,
  updateCalendarioConfig,
  getCalendarioEventos,
  crearCalendarioEvento,
  actualizarCalendarioEvento,
  borrarCalendarioEvento,
} from "../api/api";
import { Button, Card, Field, Input, Textarea, PageHeader } from "../ui";
import { Alert } from "../components/ui/feedback";
import { useConfirm } from "../components/ui/ConfirmDialog";

/*
 * CALENDARIO — agenda compartida del ayuntamiento.
 *
 * Portado de "Cambios Vivero" (ViveroSCTFE) y adaptado al modelo multi-tenant y
 * al sistema de diseño de viver-app. Los permisos los gobierna la matriz RBAC:
 *   - calendario.ver (Lectura) → ver; (Sí) → ver + CREAR citas.
 *   - calendario.gestionar     → editar/borrar citas y configurar festivos
 *     (por defecto solo el administrador del ayuntamiento).
 * No se fijan citas en fines de semana ni festivos; horas 07:00–19:00 en tramos
 * de 15 minutos.
 */

const MESES = [
  "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
  "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
];
const DIAS_SEMANA = ["L", "M", "X", "J", "V", "S", "D"];

const HORA_MIN = 7;
const HORA_MAX = 19;
const HORAS_SLOTS = (() => {
  const out = [];
  for (let h = HORA_MIN; h <= HORA_MAX; h++) {
    for (const m of [0, 15, 30, 45]) {
      if (h === HORA_MAX && m > 0) break;
      out.push(`${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`);
    }
  }
  return out;
})();

const toISO = (d) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const hoyISO = () => toISO(new Date());

function esFinDeSemana(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  const dow = new Date(y, m - 1, d).getDay(); // 0=domingo, 6=sábado
  return dow === 0 || dow === 6;
}

function buildMatriz(anyo, mes) {
  const primero = new Date(anyo, mes, 1);
  const offset = (primero.getDay() + 6) % 7; // 0=lunes
  const inicio = new Date(anyo, mes, 1 - offset);
  const dias = [];
  const cursor = new Date(inicio);
  for (let i = 0; i < 42; i++) {
    dias.push(new Date(cursor));
    cursor.setDate(cursor.getDate() + 1);
  }
  return dias;
}

const EMPTY_FORM = { titulo: "", descripcion: "", hora_inicio: "", hora_fin: "" };

const selCtrl =
  "h-[var(--control-height-md)] w-full min-w-0 rounded-[var(--radius-md)] border border-border bg-card px-2 text-body-sm text-foreground outline-none focus-visible:outline-[length:var(--focus-ring-width)] focus-visible:outline-solid focus-visible:outline-ring";

function celdaClase(otroMes, hoy, sel, noLab) {
  const base =
    "relative flex min-h-14 flex-col items-start gap-0.5 rounded-[var(--radius-md)] border p-1.5 text-body-sm tabular transition-colors";
  if (sel) return `${base} border-2 ring-ring bg-accent text-foreground font-[var(--font-weight-semibold)]`;
  if (otroMes) return `${base} border-border bg-muted/40 text-muted-foreground`;
  if (noLab) return `${base} border-border bg-muted text-muted-foreground`;
  if (hoy) return `${base} border-2 ring-ring bg-card text-foreground`;
  return `${base} border-border bg-card text-foreground hover:bg-accent`;
}

export default function Calendario() {
  useOutletContext(); // monta dentro del Layout; no necesitamos `me` aquí
  const { confirmar, dialogo } = useConfirm();

  const [cfg, setCfg] = useState(null);
  const [cargandoCfg, setCargandoCfg] = useState(true);
  const [eventos, setEventos] = useState([]);
  const [error, setError] = useState("");
  const [guardando, setGuardando] = useState(false);

  const [ref, setRef] = useState(() => {
    const n = new Date();
    return { anyo: n.getFullYear(), mes: n.getMonth() };
  });
  const [diaSel, setDiaSel] = useState(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [editandoId, setEditandoId] = useState(null);

  const [verFestivos, setVerFestivos] = useState(false);
  const [festivos, setFestivos] = useState([]);
  const [nuevoFestivo, setNuevoFestivo] = useState("");
  const [guardandoFest, setGuardandoFest] = useState(false);
  const [anioFest, setAnioFest] = useState(() => new Date().getFullYear());

  const puedeCrear = !!cfg?.puede_crear;
  const puedeGestionar = !!cfg?.puede_gestionar;
  const festivosSet = useMemo(() => new Set(cfg?.festivos || []), [cfg]);
  const esNoLaborable = useCallback(
    (iso) => !!iso && (esFinDeSemana(iso) || festivosSet.has(iso)),
    [festivosSet]
  );

  useEffect(() => {
    let vivo = true;
    setCargandoCfg(true);
    setError("");
    getCalendarioConfig()
      .then((c) => {
        if (!vivo) return;
        setCfg(c);
        setFestivos(c?.festivos || []);
      })
      .catch((e) => {
        if (!vivo) return;
        setError(e?.response?.data?.detail || "No se pudo cargar el calendario.");
      })
      .finally(() => vivo && setCargandoCfg(false));
    return () => {
      vivo = false;
    };
  }, []);

  const cargarEventos = useCallback(() => {
    if (!cfg) return;
    const desde = toISO(new Date(ref.anyo, ref.mes, 1));
    const hasta = toISO(new Date(ref.anyo, ref.mes + 1, 0));
    getCalendarioEventos(desde, hasta)
      .then((rows) => setEventos(Array.isArray(rows) ? rows : []))
      .catch((e) => setError(e?.response?.data?.detail || "No se pudieron cargar las citas."));
  }, [cfg, ref]);

  useEffect(() => {
    cargarEventos();
  }, [cargarEventos]);

  const eventosPorDia = useMemo(() => {
    const map = new Map();
    for (const ev of eventos) {
      if (!map.has(ev.fecha)) map.set(ev.fecha, []);
      map.get(ev.fecha).push(ev);
    }
    return map;
  }, [eventos]);

  const dias = useMemo(() => buildMatriz(ref.anyo, ref.mes), [ref]);
  const eventosDelDia = diaSel ? eventosPorDia.get(diaSel) || [] : [];
  const diaSelNoLaborable = diaSel ? esNoLaborable(diaSel) : false;

  const cambiarMes = (delta) => {
    setRef((r) => {
      const d = new Date(r.anyo, r.mes + delta, 1);
      return { anyo: d.getFullYear(), mes: d.getMonth() };
    });
    setDiaSel(null);
    setEditandoId(null);
    setForm(EMPTY_FORM);
  };

  const irHoy = () => {
    const n = new Date();
    setRef({ anyo: n.getFullYear(), mes: n.getMonth() });
    setDiaSel(hoyISO());
    setEditandoId(null);
    setForm(EMPTY_FORM);
  };

  const seleccionarDia = (iso) => {
    setDiaSel(iso);
    setEditandoId(null);
    setForm(EMPTY_FORM);
  };

  const empezarEdicion = (ev) => {
    setEditandoId(ev.id);
    setForm({
      titulo: ev.titulo || "",
      descripcion: ev.descripcion || "",
      hora_inicio: ev.hora_inicio || "",
      hora_fin: ev.hora_fin || "",
    });
  };

  const guardarEntrada = async () => {
    if (!diaSel) return;
    if (diaSelNoLaborable) {
      setError("No se pueden fijar citas en días no laborables (fines de semana o festivos).");
      return;
    }
    if (!form.titulo.trim()) {
      setError("El título es obligatorio.");
      return;
    }
    setGuardando(true);
    setError("");
    const payload = {
      titulo: form.titulo.trim(),
      descripcion: form.descripcion.trim() || null,
      fecha: diaSel,
      hora_inicio: form.hora_inicio || null,
      hora_fin: form.hora_fin || null,
    };
    try {
      if (editandoId) await actualizarCalendarioEvento(editandoId, payload);
      else await crearCalendarioEvento(payload);
      setForm(EMPTY_FORM);
      setEditandoId(null);
      cargarEventos();
    } catch (e) {
      setError(e?.response?.data?.detail || "No se pudo guardar la cita.");
    } finally {
      setGuardando(false);
    }
  };

  const eliminarEntrada = async (ev) => {
    const ok = await confirmar({
      title: `¿Eliminar la cita «${ev.titulo}»?`,
      confirmLabel: "Eliminar",
      destructive: true,
    });
    if (!ok) return;
    setError("");
    try {
      await borrarCalendarioEvento(ev.id);
      if (editandoId === ev.id) {
        setEditandoId(null);
        setForm(EMPTY_FORM);
      }
      cargarEventos();
    } catch (e) {
      setError(e?.response?.data?.detail || "No se pudo eliminar la cita.");
    }
  };

  const addFestivo = () => {
    const f = (nuevoFestivo || "").trim();
    if (!f) return;
    setFestivos((prev) => (prev.includes(f) ? prev : [...prev, f].sort()));
    setAnioFest(Number(f.slice(0, 4)) || anioFest);
    setNuevoFestivo("");
  };
  const removeFestivo = (f) => setFestivos((prev) => prev.filter((x) => x !== f));

  const guardarFestivos = async () => {
    setGuardandoFest(true);
    setError("");
    try {
      const res = await updateCalendarioConfig({ festivos });
      setCfg((c) => ({ ...c, festivos: res.festivos }));
      setFestivos(res.festivos || []);
      setVerFestivos(false);
    } catch (e) {
      setError(e?.response?.data?.detail || "No se pudieron guardar los festivos.");
    } finally {
      setGuardandoFest(false);
    }
  };

  const fechaLabel = (iso) => {
    if (!iso) return "";
    const [y, m, d] = iso.split("-").map(Number);
    return `${d} de ${MESES[m - 1]} de ${y}`;
  };
  const fmtFestivo = (iso) => {
    const [y, m, d] = iso.split("-").map(Number);
    return `${String(d).padStart(2, "0")}/${String(m).padStart(2, "0")}/${y}`;
  };
  const festivosDelAnio = festivos.filter((f) => f.startsWith(`${anioFest}-`)).sort();

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <PageHeader
          title="Calendario"
          description="Agenda compartida del vivero. Selecciona un día para ver o añadir citas."
        />
        {puedeGestionar && (
          <Button type="button" variant="outline" onClick={() => setVerFestivos((v) => !v)}>
            <Settings2 className="size-4" aria-hidden="true" />
            Festivos
          </Button>
        )}
      </div>

      {error ? (
        <Alert tone="error" onDismiss={() => setError("")}>
          {error}
        </Alert>
      ) : null}

      {cargandoCfg ? (
        <p className="text-muted-foreground">Cargando…</p>
      ) : verFestivos && puedeGestionar ? (
        <Card className="flex flex-col gap-4 p-[var(--card-padding)]">
          <div>
            <div className="text-body font-[var(--font-weight-semibold)]">Festivos</div>
            <p className="text-body-sm text-muted-foreground">
              Días en los que no se pueden fijar citas. Los fines de semana se bloquean siempre.
            </p>
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Añadir festivo">
              <Input type="date" value={nuevoFestivo} onChange={(e) => setNuevoFestivo(e.target.value)} />
            </Field>
            <Button type="button" variant="primary" onClick={addFestivo} disabled={!nuevoFestivo}>
              <Plus className="size-4" aria-hidden="true" />
              Añadir
            </Button>
          </div>

          <div className="flex items-center justify-between gap-2">
            <Button type="button" variant="ghost" size="icon-sm" label="Año anterior" onClick={() => setAnioFest((y) => y - 1)}>
              <ChevronLeft className="size-4" aria-hidden="true" />
            </Button>
            <div className="text-body font-[var(--font-weight-semibold)] text-foreground">
              {anioFest}{" "}
              <span className="text-body-sm font-[var(--font-weight-regular)] text-muted-foreground">
                ({festivosDelAnio.length})
              </span>
            </div>
            <Button type="button" variant="ghost" size="icon-sm" label="Año siguiente" onClick={() => setAnioFest((y) => y + 1)}>
              <ChevronRight className="size-4" aria-hidden="true" />
            </Button>
          </div>

          {festivosDelAnio.length === 0 ? (
            <p className="text-body-sm text-muted-foreground">Sin festivos en {anioFest}.</p>
          ) : (
            <ul className="flex flex-wrap gap-2">
              {festivosDelAnio.map((f) => (
                <li
                  key={f}
                  className="flex items-center gap-1.5 rounded-[var(--radius-full)] border border-border bg-muted px-3 py-1 text-body-sm tabular text-foreground"
                >
                  {fmtFestivo(f)}
                  <Button type="button" variant="ghost" size="icon-sm" label={`Quitar ${fmtFestivo(f)}`} onClick={() => removeFestivo(f)}>
                    <X className="size-3.5" aria-hidden="true" />
                  </Button>
                </li>
              ))}
            </ul>
          )}

          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => setVerFestivos(false)}>
              Cancelar
            </Button>
            <Button type="button" variant="primary" onClick={guardarFestivos} loading={guardandoFest}>
              <Save className="size-4" aria-hidden="true" />
              Guardar festivos
            </Button>
          </div>
        </Card>
      ) : (
        <div className="flex flex-col gap-4 lg:flex-row lg:items-start">
          {/* Rejilla mensual */}
          <Card className="flex min-w-0 flex-1 flex-col gap-3 p-[var(--card-padding)]">
            <div className="flex items-center justify-between gap-2">
              <div className="flex gap-1.5">
                <Button type="button" variant="outline" size="icon-sm" label="Mes anterior" onClick={() => cambiarMes(-1)}>
                  <ChevronLeft className="size-4" aria-hidden="true" />
                </Button>
                <Button type="button" variant="outline" size="icon-sm" label="Mes siguiente" onClick={() => cambiarMes(1)}>
                  <ChevronRight className="size-4" aria-hidden="true" />
                </Button>
                <Button type="button" variant="ghost" size="sm" onClick={irHoy}>
                  Hoy
                </Button>
              </div>
              <div className="text-body font-[var(--font-weight-semibold)] text-foreground">
                {MESES[ref.mes]} {ref.anyo}
              </div>
            </div>

            <div className="grid grid-cols-7 gap-1.5">
              {DIAS_SEMANA.map((d) => (
                <div key={d} className="py-1 text-center text-caption font-[var(--font-weight-semibold)] text-muted-foreground">
                  {d}
                </div>
              ))}
              {dias.map((fecha) => {
                const iso = toISO(fecha);
                const otroMes = fecha.getMonth() !== ref.mes;
                const hoy = iso === hoyISO();
                const sel = iso === diaSel;
                const noLab = esNoLaborable(iso);
                const n = (eventosPorDia.get(iso) || []).length;
                return (
                  <button
                    key={iso}
                    type="button"
                    onClick={() => seleccionarDia(iso)}
                    aria-label={`${fecha.getDate()} de ${MESES[fecha.getMonth()]}${noLab ? " (no laborable)" : ""}${n ? `, ${n} cita(s)` : ""}`}
                    aria-pressed={sel}
                    className={celdaClase(otroMes, hoy, sel, noLab)}
                  >
                    <span>{fecha.getDate()}</span>
                    {n > 0 && (
                      <span className="absolute right-1 top-1 flex size-4 items-center justify-center rounded-[var(--radius-full)] bg-primary text-[0.625rem] font-[var(--font-weight-semibold)] text-primary-foreground">
                        {n}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>

            <div className="flex flex-wrap gap-4 text-caption font-[var(--font-weight-medium)] text-muted-foreground">
              <span className="flex items-center gap-1.5">
                <span className="inline-block size-3 rounded-[var(--radius-sm)] bg-primary" aria-hidden="true" /> Con citas
              </span>
              <span className="flex items-center gap-1.5">
                <span className="inline-block size-3 rounded-[var(--radius-sm)] bg-muted" aria-hidden="true" /> No laborable
              </span>
            </div>
          </Card>

          {/* Panel del día */}
          <Card className="flex w-full flex-col gap-3 p-[var(--card-padding)] lg:max-w-sm">
            {!diaSel ? (
              <p className="text-muted-foreground">Selecciona un día del calendario.</p>
            ) : (
              <>
                <div>
                  <div className="flex items-center gap-2 text-body font-[var(--font-weight-semibold)] text-foreground">
                    <CalendarDays className="size-4 text-muted-foreground" aria-hidden="true" />
                    {fechaLabel(diaSel)}
                  </div>
                  {diaSelNoLaborable && (
                    <p className="text-body-sm text-muted-foreground">Día no laborable</p>
                  )}
                </div>

                {eventosDelDia.length === 0 ? (
                  <p className="text-body-sm text-muted-foreground">No hay citas este día.</p>
                ) : (
                  <ul className="flex flex-col gap-2">
                    {eventosDelDia.map((ev) => (
                      <li
                        key={ev.id}
                        className="flex gap-2 rounded-[var(--radius-md)] border border-border bg-muted p-3"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="font-[var(--font-weight-semibold)] text-foreground">{ev.titulo}</div>
                          {(ev.hora_inicio || ev.hora_fin) && (
                            <div className="text-caption tabular text-muted-foreground">
                              {ev.hora_inicio || "—"}
                              {ev.hora_fin ? ` – ${ev.hora_fin}` : ""}
                            </div>
                          )}
                          {ev.descripcion && (
                            <div className="whitespace-pre-wrap text-body-sm text-muted-foreground">{ev.descripcion}</div>
                          )}
                          {ev.created_by && (
                            <div className="text-caption text-muted-foreground">— {ev.created_by}</div>
                          )}
                        </div>
                        {puedeGestionar && (
                          <div className="flex flex-col gap-1">
                            <Button type="button" variant="ghost" size="icon-sm" label="Editar cita" onClick={() => empezarEdicion(ev)}>
                              <Pencil className="size-3.5" aria-hidden="true" />
                            </Button>
                            <Button type="button" variant="destructive" size="icon-sm" label="Eliminar cita" onClick={() => eliminarEntrada(ev)}>
                              <Trash2 className="size-3.5" aria-hidden="true" />
                            </Button>
                          </div>
                        )}
                      </li>
                    ))}
                  </ul>
                )}

                {/* Formulario: crear (puedeCrear) o editar (puedeGestionar) */}
                {(editandoId ? puedeGestionar : puedeCrear) ? (
                  diaSelNoLaborable ? (
                    <p className="rounded-[var(--radius-md)] border border-border bg-muted p-3 text-body-sm text-muted-foreground">
                      No se pueden añadir citas en días no laborables (fines de semana o festivos).
                    </p>
                  ) : (
                    <div className="flex flex-col gap-2 rounded-[var(--radius-md)] border border-border bg-muted p-3">
                      <div className="text-body-sm font-[var(--font-weight-semibold)] text-foreground">
                        {editandoId ? "Editar cita" : "Nueva cita"}
                      </div>
                      <Field label="Título">
                        <Input
                          value={form.titulo}
                          onChange={(e) => setForm((f) => ({ ...f, titulo: e.target.value }))}
                          placeholder="Título de la cita"
                        />
                      </Field>
                      <Field label="Descripción (opcional)">
                        <Textarea
                          rows={3}
                          value={form.descripcion}
                          onChange={(e) => setForm((f) => ({ ...f, descripcion: e.target.value }))}
                        />
                      </Field>
                      <div className="flex gap-2">
                        <Field label="Hora inicio" className="flex-1">
                          <select
                            value={form.hora_inicio}
                            onChange={(e) => setForm((f) => ({ ...f, hora_inicio: e.target.value }))}
                            aria-label="Hora de inicio"
                            className={selCtrl}
                          >
                            <option value="">—</option>
                            {HORAS_SLOTS.map((h) => (
                              <option key={h} value={h}>{h}</option>
                            ))}
                          </select>
                        </Field>
                        <Field label="Fin (estimada)" className="flex-1">
                          <select
                            value={form.hora_fin}
                            onChange={(e) => setForm((f) => ({ ...f, hora_fin: e.target.value }))}
                            aria-label="Hora de fin estimada"
                            className={selCtrl}
                          >
                            <option value="">—</option>
                            {HORAS_SLOTS.map((h) => (
                              <option key={h} value={h}>{h}</option>
                            ))}
                          </select>
                        </Field>
                      </div>
                      <div className="flex gap-2">
                        <Button type="button" variant="primary" onClick={guardarEntrada} loading={guardando}>
                          <Save className="size-4" aria-hidden="true" />
                          {editandoId ? "Guardar cambios" : "Añadir cita"}
                        </Button>
                        {editandoId && (
                          <Button
                            type="button"
                            variant="ghost"
                            onClick={() => {
                              setEditandoId(null);
                              setForm(EMPTY_FORM);
                            }}
                          >
                            Cancelar
                          </Button>
                        )}
                      </div>
                    </div>
                  )
                ) : (
                  <p className="text-body-sm text-muted-foreground">
                    Solo lectura: no tienes permiso para añadir citas.
                  </p>
                )}
              </>
            )}
          </Card>
        </div>
      )}

      {dialogo}
    </div>
  );
}
