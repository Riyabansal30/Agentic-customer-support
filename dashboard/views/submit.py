import streamlit as st

from client import request


def render() -> None:
    st.title("New ticket")
    st.caption("The ticket is submitted to the API. The worker classifies and investigates it.")
    query = st.text_input("Find a customer", placeholder="Name or email")
    customers = request("GET", "/customers", params={"q": query, "limit": 20})
    if not customers:
        st.info("No customers match. Create the customer through the API before opening a ticket.")
        return
    labels = {f"{item['name']} · {item['email']}": item["customer_id"] for item in customers}
    choice = st.selectbox("Customer", list(labels))
    customer_id = labels[choice]
    orders = request("GET", f"/customers/{customer_id}/orders")
    order_labels = {"No order": None}
    order_labels.update(
        {f"Order {item['order_id']} · {item['order_status']} · {item['order_amount']}": item["order_id"] for item in orders}
    )
    order_choice = st.selectbox("Order", list(order_labels))
    description = st.text_area("Customer complaint", height=140, placeholder="Describe the problem in the customer's words.")
    if st.button("Submit ticket", type="primary", disabled=not description.strip()):
        with st.spinner("Submitting"):
            ticket = request(
                "POST",
                "/tickets",
                json={
                    "customer_id": customer_id,
                    "order_id": order_labels[order_choice],
                    "issue_description": description.strip(),
                    "source": "manual",
                },
            )
        st.success(f"Ticket {ticket['ticket_id']} is {ticket['status']}. The worker will pick it up.")
