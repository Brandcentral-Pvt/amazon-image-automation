import { Link } from "react-router-dom";
import { Heading, Panel } from "../components/Common";

export function HelpPage() {
  return (
    <>
      <Heading
        eyebrow="OPERATOR GUIDE"
        title="Run, inspect, improve"
        description="A practical guide to this local website-based image workflow."
      />
      <div className="help-grid">
        <Panel title="Start a product">
          <ol className="prose-list">
            <li>
              Open <Link to="/asins">ASINs</Link>, paste a product ID or Amazon
              URL, and choose Add and scrape.
            </li>
            <li>
              Wait for the scrape job to complete. Check that reference images
              were saved.
            </li>
            <li>
              Open <Link to="/generation">Generation</Link>, choose the product
              and image slots, then queue the job.
            </li>
            <li>
              Review every saved image in the product page or{" "}
              <Link to="/images">Image library</Link>. Approve accurate images
              or reject them with correction notes.
            </li>
            <li>
              Download reviewed images. Upload decisions remain with the
              operator.
            </li>
          </ol>
        </Panel>
        <Panel title="Connect Gemini from the dashboard">
          <p>
            Open <Link to="/settings">Settings</Link> and select Connect Gemini.
            The API opens normal installed Google Chrome on the computer running
            the API. Sign in to Google there, then close all windows using that
            dedicated Chrome profile.
          </p>
          <p>
            Return to Settings, select Start saved Gemini session and then Check
            Gemini login. Chrome reuses its saved profile and cookies across
            application restarts. The API never exports Google cookies.
          </p>
          <p>
            If you are signed out later, close that Chrome window and select Sign
            in again. Google may still expire or revoke your session.
          </p>
          <p className="muted">
            The browser controls are local by default and require an administrator session. A
            reachable Chrome debugger is not proof that Gemini can generate
            an image or that your account has quota remaining.
          </p>
        </Panel>
        <Panel title="Use ChatGPT website generation">
          <p>
            In <Link to="/settings">Settings</Link>, choose ChatGPT under
            Generation provider. Sign in to chatgpt.com in the dedicated local
            Chrome profile that exposes the CDP endpoint. This website mode does
            not use an OpenAI API key; the dashboard never stores passwords or
            browser cookies.
          </p>
          <p>
            ChatGPT uses one fresh conversation per prompt, attaches verified
            product references, and runs sequentially. The optional AI prompt
            planner requests a structured plan for all eight panels; local
            product-fidelity and slot rules are still appended to every prompt.
            A failed plan falls back to local product-derived prompts.
          </p>
          <p className="muted">
            ChatGPT's web UI and image access can change. Browser reachability
            does not confirm sign-in or image-generation entitlement. Test a
            small batch and review every panel before production use.
          </p>
        </Panel>
        <Panel title="Pause, cancel and retry">
          <p>
            Jobs run through one worker so browser sessions and output writes do
            not overlap.
          </p>
          <p>
            Pause and cancel take effect at a safe checkpoint. An image request
            already submitted to Gemini can finish before the worker stops.
          </p>
          <p>
            Retry queues remaining work. Successful saved images are reused
            unless Replace completed images is selected.
          </p>
          <p>
            After a server restart, inspect interrupted jobs and retry
            deliberately. Submission uncertainty is reported instead of silently
            sending the same generation again.
          </p>
        </Panel>
        <Panel title="What completion means">
          <p>
            Technical completion means an output was saved and passed the
            configured file checks. It does not prove an exact garment, face,
            pattern, product claim, or marketplace policy match.
          </p>
          <p>
            Human approval is recorded separately. Replacing or editing an
            output invalidates its previous review.
          </p>
          <p>
            Watermark engine results distinguish removed, no mark detected,
            disabled, skipped and error. Review the recorded detail instead of
            assuming every output is clean.
          </p>
        </Panel>
        <Panel title="Troubleshooting">
          <dl className="help-list">
            <dt>API cannot be reached</dt>
            <dd>
              Start the backend, confirm its address and allowed dashboard
              origin, then sign in with your individual account. Remote sign-in requires HTTPS.
            </dd>
            <dt>Scrape failed</dt>
            <dd>
              Read the recorded error. Check the ASIN and whether Amazon
              presented an interstitial or captcha.
            </dd>
            <dt>No generated image</dt>
            <dd>
              Inspect the job error and Gemini session. Resolve sign-in,
              reference upload, or selector issues before retrying.
            </dd>
            <dt>Settings will not save</dt>
            <dd>
              Finish, cancel or resolve unfinished jobs. Validation errors
              identify the value that needs correction.
            </dd>
          </dl>
        </Panel>
        <Panel title="Data and access">
          <p>
            Your individual session authorizes operations. The session token stays in session
            storage and is sent only in request headers. Image previews use
            authenticated downloads, not token-bearing URLs.
          </p>
          <p>
            Product metadata, images, manifests, and job history stay in the
            server's configured directories. The dashboard shows those actual
            records.
          </p>
          <p>
            Do not share account credentials or expose a Chrome debugging endpoint to
            the internet.
          </p>
        </Panel>
      </div>
    </>
  );
}
