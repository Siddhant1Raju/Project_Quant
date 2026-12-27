import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { DatePicker } from "@/components/ui/date-picker";

describe("DatePicker", () => {
  it("renders ISO value and selects a day in UTC", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<DatePicker value="2025-01-15" onChange={onChange} aria-label="Start UTC" />);

    const trigger = screen.getByRole("button", { name: "Start UTC" });
    expect(trigger).toHaveTextContent("2025-01-15");

    await user.click(trigger);
    await user.click(screen.getByRole("button", { name: "2025-01-20" }));
    expect(onChange).toHaveBeenCalledWith("2025-01-20");
  });

  it("navigates across months and years and respects min/max bounds", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(
      <DatePicker
        value="2025-03-10"
        min="2025-03-05"
        max="2025-03-20"
        onChange={onChange}
        aria-label="Bounded date"
      />,
    );

    await user.click(screen.getByRole("button", { name: "Bounded date" }));
    expect(screen.getByRole("button", { name: "2025-03-04" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "2025-03-21" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "March" }));
    await user.click(screen.getByRole("button", { name: "Jan" }));
    expect(screen.getByRole("button", { name: "January" })).toBeInTheDocument();
  });

  it("drills into year grid and picks a different year and month", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<DatePicker value="2025-01-01" onChange={onChange} aria-label="Pick year" />);

    await user.click(screen.getByRole("button", { name: "Pick year" }));
    await user.click(screen.getByRole("button", { name: "2025" }));
    await user.click(screen.getByRole("button", { name: "2024" }));
    await user.click(screen.getByRole("button", { name: "Feb" }));
    await user.click(screen.getByRole("button", { name: "2024-02-29" }));
    expect(onChange).toHaveBeenCalledWith("2024-02-29");
  });
});
