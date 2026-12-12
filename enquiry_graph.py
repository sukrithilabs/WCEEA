"""LangGraph orchestration for the shared enquiry workflow."""
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from enquiries import EnquiryContext, Enquiries, Reply
from replay import Event


class EnquiryState(TypedDict, total=False):
    event: Event
    context: EnquiryContext
    reply: Reply
    output: str


class GraphEnquiries:
    def __init__(self, enquiries: Enquiries):
        self.enquiries = enquiries
        self.state = enquiries.state
        builder = StateGraph(EnquiryState)
        nodes = (
            ("record_inbound", self._record_inbound),
            ("retrieve_context", self._retrieve_context),
            ("draft_reply", self._draft_reply),
            ("review_reply", self._review_reply),
            ("record_outbound", self._record_outbound),
        )
        previous = START
        for name, node in nodes:
            builder.add_node(name, node)
            builder.add_edge(previous, name)
            previous = name
        builder.add_edge(previous, END)
        self.graph = builder.compile()

    def receive(self, event: Event) -> str:
        return self.graph.invoke({"event": event})["output"]

    def receive_with_trace(self, event: Event) -> tuple[str, list[str]]:
        nodes = []
        output = None
        for batch in self.graph.stream({"event": event}, stream_mode="updates"):
            for node, update in batch.items():
                nodes.append(node)
                if node == "record_outbound":
                    output = update["output"]
        if output is None:
            raise RuntimeError("The enquiry graph finished without a reply.")
        return output, nodes

    def _record_inbound(self, state: EnquiryState):
        self.enquiries.record_inbound(state["event"])
        return {}

    def _retrieve_context(self, state: EnquiryState):
        return {"context": self.enquiries.load_context(state["event"])}

    def _draft_reply(self, state: EnquiryState):
        return {"reply": self.enquiries.draft(state["event"], state["context"])}

    def _review_reply(self, state: EnquiryState):
        return {"reply": self.enquiries.review(state["reply"])}

    def _record_outbound(self, state: EnquiryState):
        return {"output": self.enquiries.record_outbound(
            state["event"], state["context"], state["reply"]
        )}
