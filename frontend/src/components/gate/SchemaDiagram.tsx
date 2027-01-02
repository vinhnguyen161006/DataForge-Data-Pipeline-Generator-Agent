import type { DataDesign } from "../../api/types";

const WIDTH = 520;
const FACT = { x: 185, width: 150, height: 70 };
const DIMENSION = { width: 150, height: 44 };
const ROW = DIMENSION.height + 10;
const MARGIN = 10;

function shorten(text: string, max: number): string {
  return text.length > max ? `${text.slice(0, max - 3)}...` : text;
}

export function SchemaDiagram({ design, factName }: { design: DataDesign; factName: string }) {
  const fact = design.facts.find((candidate) => candidate.name === factName) ?? design.facts[0];
  const parents = new Set(
    design.relationships
      .filter((relation) => relation.child_table === fact.name)
      .map((relation) => relation.parent_table),
  );
  const shown = design.dimensions.filter((dimension) => parents.has(dimension.name));
  const hidden = design.dimensions.length - shown.length;
  const rows = Math.max(Math.ceil(shown.length / 2), 2);
  const height = rows * ROW + 2 * MARGIN + (hidden > 0 ? 20 : 0);
  const center = { x: FACT.x + FACT.width / 2, y: MARGIN + (rows * ROW - 10) / 2 };
  const slots = shown.map((_, index) => ({
    x: index % 2 === 0 ? MARGIN : WIDTH - MARGIN - DIMENSION.width,
    y: MARGIN + Math.floor(index / 2) * ROW,
  }));
  const label = `Star schema: ${fact.name} joined to ${
    shown.map((dimension) => dimension.name).join(", ") || "no dimensions"
  }`;

  return (
    <svg viewBox={`0 0 ${WIDTH} ${height}`} className="gt-diagram" role="img" aria-label={label}>
      <g stroke="#958D84" strokeWidth="1.3">
        {shown.map((dimension, index) => (
          <line
            key={dimension.name}
            x1={center.x}
            y1={center.y}
            x2={slots[index].x + DIMENSION.width / 2}
            y2={slots[index].y + DIMENSION.height / 2}
          />
        ))}
      </g>
      <rect
        x={FACT.x}
        y={center.y - FACT.height / 2}
        width={FACT.width}
        height={FACT.height}
        fill="#111111"
      />
      <text
        x={center.x}
        y={center.y - 4}
        fill="#FFFFFF"
        fontFamily="JetBrains Mono"
        fontSize="13"
        textAnchor="middle"
      >
        {shorten(fact.name, 20)}
      </text>
      <text
        x={center.x}
        y={center.y + 16}
        fill="#B7B1AA"
        fontFamily="Inter"
        fontSize="11"
        textAnchor="middle"
      >
        fact &middot; {fact.measures.length} measure{fact.measures.length === 1 ? "" : "s"}
      </text>
      {shown.map((dimension, index) => {
        const slot = slots[index];
        return (
          <g key={dimension.name}>
            <rect
              x={slot.x}
              y={slot.y}
              width={DIMENSION.width}
              height={DIMENSION.height}
              fill="#FFFFFF"
              stroke="#D9CEC1"
            />
            <text
              x={slot.x + DIMENSION.width / 2}
              y={slot.y + 19}
              fill="#111111"
              fontFamily="JetBrains Mono"
              fontSize="12"
              textAnchor="middle"
            >
              {shorten(dimension.name, 20)}
            </text>
            <text
              x={slot.x + DIMENSION.width / 2}
              y={slot.y + 35}
              fill="#958D84"
              fontFamily="Inter"
              fontSize="10.5"
              textAnchor="middle"
            >
              {shorten(`key: ${dimension.business_key.join(", ")}`, 24)}
            </text>
          </g>
        );
      })}
      {hidden > 0 && (
        <text
          x={WIDTH - MARGIN}
          y={height - 6}
          fill="#77716B"
          fontFamily="Inter"
          fontSize="11"
          textAnchor="end"
        >
          +{hidden} dimension{hidden === 1 ? "" : "s"} not joined to this fact directly
        </text>
      )}
    </svg>
  );
}
