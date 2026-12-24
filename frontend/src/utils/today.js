import dayjs from "@/utils/dayjs"

/** Today where the person is, as YYYY-MM-DD. toISOString() gives the date in Greenwich: in
 * India that is yesterday until half past five in the morning. */
export const todayISO = () => dayjs().format("YYYY-MM-DD")
