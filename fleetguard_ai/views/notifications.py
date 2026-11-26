"""Page 7: Customer Notifications (in-app simulator)."""
import streamlit as st

from services import notification_service, reporting
from views import ui


def render(conn):
    st.title("Customer Notifications")
    st.warning("Simulator: messages are stored and shown here only. Nothing is sent by e-mail or SMS unless real delivery "
               "is explicitly configured with environment variables, and a message is marked 'Sent' only if the SMTP call succeeded.")
    d = reporting.df(conn, "SELECT * FROM notifications ORDER BY notification_id DESC")
    if d.empty:
        st.info("No notifications yet. They are created when the agent reassigns, delays or cancels bookings.")
        return
    f = st.columns(3)
    t = f[0].multiselect("Type", notification_service.TYPES)
    q = f[1].text_input("Search booking / customer")
    if t:
        d = d[d["type"].isin(t)]
    if q:
        d = d[d[["booking_id", "customer_name"]].apply(lambda c: c.str.contains(q, case=False)).any(axis=1)]
    ui.table(d[["notification_id", "created_at", "booking_id", "customer_name", "type", "reason", "delivery_status"]], height=300)
    st.subheader("Message preview")
    if d.empty:
        return
    pick = st.selectbox("Notification", d["notification_id"].tolist(),
                        format_func=lambda i: f"#{i} - {d.set_index('notification_id').loc[i, 'type']} - {d.set_index('notification_id').loc[i, 'booking_id']}")
    n = d.set_index("notification_id").loc[pick]
    st.markdown(f"**To:** {n['customer_name']} (fictional) | **Booking:** {n['booking_id']} | **Time:** {n['created_at']}")
    st.info(n["message"])
    st.caption(f"Reason: {n['reason']} | Delivery status: {n['delivery_status']}")
