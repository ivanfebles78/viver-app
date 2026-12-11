import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const outletContext = { me: { username: "jefa", rol: "admin" } };

vi.mock("react-router-dom", async (orig) => ({
  ...(await orig()),
  useOutletContext: () => outletContext,
}));

vi.mock("../api/api", () => ({
  getCalendarioConfig: vi.fn(),
  updateCalendarioConfig: vi.fn(),
  getCalendarioEventos: vi.fn(),
  crearCalendarioEvento: vi.fn(),
  actualizarCalendarioEvento: vi.fn(),
  borrarCalendarioEvento: vi.fn(),
}));

import * as api from "../api/api";
import Calendario from "./Calendario";

// Fijamos SOLO la fecha (no los timers) para que el mes por defecto sea
// diciembre de 2026 de forma determinista; userEvent sigue usando timers reales.
// 2026-12-14 es lunes; 2026-12-13 es domingo.
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2026, 11, 14, 9, 0, 0));
  vi.clearAllMocks();
  api.getCalendarioEventos.mockResolvedValue([]);
});

afterEach(() => {
  vi.useRealTimers();
});

const user = () => userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

describe("Calendario", () => {
  it("admin ve el botón de festivos y puede crear citas en un día laborable", async () => {
    api.getCalendarioConfig.mockResolvedValue({ festivos: [], puede_ver: true, puede_crear: true, puede_gestionar: true });
    api.crearCalendarioEvento.mockResolvedValue({});
    const u = user();
    render(<Calendario />);

    expect(await screen.findByRole("button", { name: /festivos/i })).toBeInTheDocument();

    await u.click(screen.getByRole("button", { name: /^14 de Diciembre/i }));
    await u.type(screen.getByPlaceholderText(/título de la cita/i), "Reunión");
    await u.selectOptions(screen.getByLabelText("Hora de inicio"), "09:00");
    await u.click(screen.getByRole("button", { name: /añadir cita/i }));

    await waitFor(() => expect(api.crearCalendarioEvento).toHaveBeenCalled());
    expect(api.crearCalendarioEvento.mock.calls[0][0]).toEqual({
      titulo: "Reunión",
      descripcion: null,
      fecha: "2026-12-14",
      hora_inicio: "09:00",
      hora_fin: null,
    });
  });

  it("bloquea añadir citas en un día no laborable (fin de semana)", async () => {
    api.getCalendarioConfig.mockResolvedValue({ festivos: [], puede_ver: true, puede_crear: true, puede_gestionar: true });
    const u = user();
    render(<Calendario />);
    await screen.findByRole("button", { name: /festivos/i });

    await u.click(screen.getByRole("button", { name: /^13 de Diciembre.*no laborable/i }));
    expect(await screen.findByText(/no se pueden añadir citas en días no laborables/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /añadir cita/i })).not.toBeInTheDocument();
  });

  it("un usuario de solo lectura no ve festivos ni formulario de alta", async () => {
    api.getCalendarioConfig.mockResolvedValue({ festivos: [], puede_ver: true, puede_crear: false, puede_gestionar: false });
    const u = user();
    render(<Calendario />);
    // Espera a que cargue (el encabezado siempre está)
    await screen.findByText("Calendario");
    expect(screen.queryByRole("button", { name: /festivos/i })).not.toBeInTheDocument();

    await u.click(screen.getByRole("button", { name: /^14 de Diciembre/i }));
    expect(screen.getByText(/solo lectura: no tienes permiso para añadir citas/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /añadir cita/i })).not.toBeInTheDocument();
  });
});
