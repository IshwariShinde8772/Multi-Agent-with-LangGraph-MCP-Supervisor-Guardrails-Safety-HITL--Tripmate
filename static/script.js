let currentThreadId = localStorage.getItem("travel_thread_id") || null;
let latestAnswerMarkdown = "";
let approvalInProgress = false;

function setPrompt(text) {
    document.getElementById("userInput").value = text;
}

function showError(message) {
    const errorBox = document.getElementById("errorBox");

    errorBox.textContent = message;
    errorBox.classList.remove("hidden");
}

function hideError() {
    const errorBox = document.getElementById("errorBox");

    errorBox.classList.add("hidden");
    errorBox.textContent = "";
}

function setLoading(isLoading) {
    const sendBtn = document.getElementById("sendBtn");
    const btnText = document.getElementById("btnText");
    const btnLoader = document.getElementById("btnLoader");
    const resultSection = document.getElementById("resultSection");
    const loadingCard = document.getElementById("loading-card");
    const answerCard = document.getElementById("answerCard");
    const workflowStatus = document.getElementById("workflowStatus");
    const approvalPanel = document.getElementById("approvalPanel");

    sendBtn.disabled = isLoading;

    if (isLoading) {
        btnText.classList.add("hidden");
        btnLoader.classList.remove("hidden");
        resultSection.classList.remove("hidden");
        loadingCard.hidden = false;
        answerCard.classList.add("hidden");
        workflowStatus.hidden = true;
        approvalPanel.hidden = true;
        resultSection.scrollIntoView({ behavior: "smooth", block: "start" });
    } else {
        btnText.classList.remove("hidden");
        btnLoader.classList.add("hidden");
        loadingCard.hidden = true;
    }
}

function formatPlanMarkdown(answer) {
    const sectionNames = "Trip Summary|Flight Information|Hotel Suggestions|Weather Information|Day-by-Day Itinerary|Estimated Budget|Estimated Costs?|Estimated Trip Budget|Estimated Trip Costs?|Trip Cost Estimate|Cost Estimate|Cost Estimation|Cost Breakdown|Budget Breakdown|Final Recommendations";

    return answer
        .replace(/^```(?:markdown)?\s*([\s\S]*?)```$/i, "$1")
        .replace(
            new RegExp("^[ \\t]*(?:#{1,3}[ \\t]*)?(?:\\*\\*)?(?:\\d+[.)][ \\t]*)?(" + sectionNames + ")(?:\\*\\*)?[ \\t]*:?[ \\t]*(?:\\*\\*)?[ \\t]*(.*?)\\s*$", "gim"),
            function(_match, title, rest) {
                const heading = /budget|cost/i.test(title) ? "Estimated Budget" : title;
                return "## " + heading + (rest ? "\n\n" + rest.trim() : "");
            }
        )
        .replace(
            /^[ \t]*(?:#{1,4}[ \t]*)?(?:\*\*)?(Day\s+\d+\s*[:—–-].+?)(?:\*\*)?[ \t]*$/gim,
            "### $1"
        );
}

function moveBudgetSectionToEnd(resultBox) {
    const budgetHeading = Array.from(resultBox.querySelectorAll("h2")).find((heading) =>
        /budget|cost/i.test(heading.textContent)
    );

    if (!budgetHeading) {
        return;
    }

    const sectionNodes = [];
    let node = budgetHeading;

    while (node && (node === budgetHeading || node.nodeName !== "H2")) {
        const nextNode = node.nextSibling;
        sectionNodes.push(node);
        node = nextNode;
    }

    const section = document.createDocumentFragment();
    sectionNodes.forEach((sectionNode) => section.appendChild(sectionNode));
    resultBox.appendChild(section);
}

function showResult(answer, threadId) {
    latestAnswerMarkdown = answer;

    const resultSection = document.getElementById("resultSection");
    const resultBox = document.getElementById("resultBox");
    const threadInfo = document.getElementById("threadInfo");
    const answerCard = document.getElementById("answerCard");
    const formattedAnswer = formatPlanMarkdown(answer);

    answerCard.classList.remove("hidden");

    if (typeof marked !== "undefined") {
        const renderedAnswer = marked.parse(formattedAnswer, {
            gfm: true,
            breaks: false
        });
        resultBox.innerHTML = typeof DOMPurify !== "undefined"
            ? DOMPurify.sanitize(renderedAnswer)
            : renderedAnswer;
        moveBudgetSectionToEnd(resultBox);
    } else {
        resultBox.innerText = formattedAnswer;
    }

    threadInfo.textContent = `Thread ID: ${threadId}`;

    resultSection.classList.remove("hidden");

    resultSection.scrollIntoView({
        behavior: "smooth",
        block: "start"
    });
}

function renderWorkflowStatus(data) {
    const workflowStatus = document.getElementById("workflowStatus");
    const guardrailStatus = document.getElementById("guardrailStatus");
    const approvalStatus = document.getElementById("approvalStatus");
    const agentRoute = document.getElementById("agentRoute");
    const approvalPanel = document.getElementById("approvalPanel");
    const approvalRequest = document.getElementById("approvalRequest");
    const feedback = document.getElementById("approvalFeedback");

    workflowStatus.hidden = false;

    if (data.guardrail_allowed === false) {
        guardrailStatus.textContent = "Guardrail blocked";
        guardrailStatus.className = "status-badge status-badge-blocked";
    } else {
        guardrailStatus.textContent = "Guardrail passed";
        guardrailStatus.className = "status-badge";
    }

    if (data.requires_approval) {
        approvalStatus.textContent = "Human review pending";
        approvalStatus.className = "status-badge status-badge-review";
        approvalPanel.hidden = false;
        approvalRequest.textContent = data.approval_request || "Please review the draft before the final plan is created.";
    } else if (data.approved === true) {
        approvalStatus.textContent = "Human approved";
        approvalStatus.className = "status-badge status-badge-approved";
        approvalPanel.hidden = true;
    } else if (data.approved === false && data.human_feedback) {
        approvalStatus.textContent = "Revisions applied";
        approvalStatus.className = "status-badge status-badge-revision";
        approvalPanel.hidden = true;
    } else {
        approvalStatus.textContent = data.guardrail_allowed === false ? "Request stopped" : "Automatic completion";
        approvalStatus.className = "status-badge status-badge-neutral";
        approvalPanel.hidden = true;
    }

    agentRoute.replaceChildren();
    const agents = Array.isArray(data.selected_agents) ? data.selected_agents : [];

    if (agents.length) {
        agents.forEach((agentName) => {
            const label = agentName.replace(/_agent$/, "").replace(/_/g, " ");
            const chip = document.createElement("span");
            chip.className = "agent-chip";
            chip.textContent = label;
            agentRoute.appendChild(chip);
        });
    } else if (data.guardrail_allowed === false) {
        const chip = document.createElement("span");
        chip.className = "agent-chip agent-chip-blocked";
        chip.textContent = "No travel agents routed";
        agentRoute.appendChild(chip);
    }

    feedback.value = "";
}

async function submitApproval(approved) {
    if (!currentThreadId || approvalInProgress) {
        return;
    }

    const feedback = document.getElementById("approvalFeedback").value.trim();

    if (!approved && !feedback) {
        showError("Please provide revision feedback when requesting changes.");
        document.getElementById("approvalFeedback").focus();
        return;
    }

    hideError();
    approvalInProgress = true;

    const approveBtn = document.getElementById("approveBtn");
    const revisionBtn = document.getElementById("revisionBtn");
    approveBtn.disabled = true;
    revisionBtn.disabled = true;

    try {
        const response = await fetch("/api/travel/approve", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                thread_id: currentThreadId,
                approved: approved,
                feedback: feedback
            })
        });

        const data = await response.json();

        if (!response.ok || !data.success) {
            throw new Error(data.error || "Could not submit your review.");
        }

        document.getElementById("loading-card").hidden = false;
        document.getElementById("answerCard").classList.add("hidden");
        document.getElementById("approvalPanel").hidden = true;

        await new Promise((resolve) => setTimeout(resolve, 350));

        document.getElementById("loading-card").hidden = true;
        renderWorkflowStatus(data);
        showResult(data.answer || data.final_response || data.itinerary, data.thread_id);
    } catch (error) {
        showError(error.message);
    } finally {
        approvalInProgress = false;
        approveBtn.disabled = false;
        revisionBtn.disabled = false;
    }
}

async function sendMessage() {
    hideError();

    const input = document.getElementById("userInput");
    const message = input.value.trim();

    if (!message) {
        showError("Please enter your travel request first.");
        return;
    }

    setLoading(true);

    try {
        const response = await fetch("/api/travel", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                message: message,
                thread_id: currentThreadId
            })
        });

        const data = await response.json();

        if (!response.ok || !data.success) {
            throw new Error(data.error || "Something went wrong.");
        }

        currentThreadId = data.thread_id;
        localStorage.setItem("travel_thread_id", currentThreadId);

        renderWorkflowStatus(data);
        showResult(data.answer || data.itinerary, data.thread_id);

    } catch (error) {
        showError(error.message);
    } finally {
        setLoading(false);
    }
}

function copyResult() {
    const resultBox = document.getElementById("resultBox");
    const text = resultBox.innerText;

    if (!text) {
        return;
    }

    navigator.clipboard.writeText(text)
        .then(() => {
            const copyBtn = document.querySelector(".copy-btn");
            const oldText = copyBtn.textContent;

            copyBtn.textContent = "Copied!";

            setTimeout(() => {
                copyBtn.textContent = oldText;
            }, 1400);
        })
        .catch(() => {
            showError("Could not copy result.");
        });
}

function downloadPDF() {
    const pdfContent = document.getElementById("pdfContent");

    if (!latestAnswerMarkdown || !pdfContent) {
        showError("No travel plan available to download.");
        return;
    }

    const downloadBtn = document.querySelector(".download-btn");
    const downloadLabel = downloadBtn.querySelector(".download-label") || downloadBtn;
    const oldText = downloadLabel.textContent;

    if (typeof html2pdf !== "function") {
        showError("PDF export could not load. Check your internet connection and try again.");
        return;
    }

    downloadLabel.textContent = "Preparing PDF...";
    downloadBtn.disabled = true;

    const options = {
        margin: [0.55, 0.5, 0.65, 0.5],
        filename: "ai-travel-plan.pdf",
        image: {
            type: "jpeg",
            quality: 0.98
        },
        html2canvas: {
            scale: 1.25,
            useCORS: true,
            backgroundColor: "#ffffff",
            windowWidth: Math.max(
                document.documentElement.clientWidth,
                pdfContent.scrollWidth
            ),
            windowHeight: Math.ceil(pdfContent.scrollHeight * 1.05),
            scrollY: 0
        },
        jsPDF: {
            unit: "in",
            format: "a4",
            orientation: "portrait"
        },
        pagebreak: {
            mode: ["css"]
        }
    };

    function restoreDownloadButton() {
        downloadLabel.textContent = oldText;
        downloadBtn.disabled = false;
    }

    try {
        html2pdf()
            .set(options)
            .from(pdfContent)
            .toPdf()
            .get("pdf")
            .then(function(pdf) {
                const pageCount = pdf.internal.getNumberOfPages();
                const pageWidth = pdf.internal.pageSize.getWidth();
                const pageHeight = pdf.internal.pageSize.getHeight();

                for (let page = 1; page <= pageCount; page += 1) {
                    pdf.setPage(page);
                    pdf.setFontSize(8);
                    pdf.setTextColor(125, 139, 131);
                    pdf.text("TRIPMATE | YOUR PERSONAL TRAVEL PLAN", 0.5, pageHeight - 0.25);
                    pdf.text(page + " / " + pageCount, pageWidth - 0.5, pageHeight - 0.25, {
                        align: "right"
                    });
                }
            })
            .save()
            .then(restoreDownloadButton)
            .catch(() => {
                restoreDownloadButton();
                showError("Could not download PDF.");
            });
    } catch (_error) {
        restoreDownloadButton();
        showError("Could not download PDF.");
    }
}

document.addEventListener("keydown", function(event) {
    if (event.ctrlKey && event.key === "Enter") {
        sendMessage();
    }
});

document.addEventListener("DOMContentLoaded", function() {
    const menuToggle = document.querySelector(".menu-toggle");
    const primaryNav = document.getElementById("primary-navigation");

    if (menuToggle && primaryNav) {
        menuToggle.addEventListener("click", function() {
            const isOpen = menuToggle.getAttribute("aria-expanded") === "true";
            menuToggle.setAttribute("aria-expanded", String(!isOpen));
            primaryNav.classList.toggle("nav-open", !isOpen);
        });

        primaryNav.querySelectorAll("a").forEach((link) => {
            link.addEventListener("click", function() {
                menuToggle.setAttribute("aria-expanded", "false");
                primaryNav.classList.remove("nav-open");
            });
        });
    }

    document.querySelectorAll(".destination-card[data-prompt]").forEach((card) => {
        card.addEventListener("click", function() {
            setPrompt(card.dataset.prompt);
            document.getElementById("planner").scrollIntoView({
                behavior: "smooth",
                block: "start"
            });
            document.getElementById("userInput").focus();
        });
    });
});