import { NextResponse } from "next/server";
import pool from "@/lib/db";

// Takes no input, so without this the build could prerender one fixed answer.
export const dynamic = "force-dynamic";

/** Traces in the last 1, 5, 15 and 60 minutes, by the database's clock. */
export async function GET() {
  const { rows } = await pool.query(`
    SELECT
      COUNT(*) FILTER (WHERE created_at >= now() - interval '1 minute') AS m1,
      COUNT(*) FILTER (WHERE created_at >= now() - interval '5 minutes') AS m5,
      COUNT(*) FILTER (WHERE created_at >= now() - interval '15 minutes') AS m15,
      COUNT(*) AS m60
    FROM traces
    WHERE created_at >= now() - interval '1 hour'
  `);
  const r = rows[0];

  return NextResponse.json({
    m1: Number(r.m1),
    m5: Number(r.m5),
    m15: Number(r.m15),
    m60: Number(r.m60),
  });
}
