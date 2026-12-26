import { OverviewTop } from "./overview-view";
import { useSlow } from "./admin-shell";

/**
 * The Overview before its numbers are there. Everything has the size that it will have, and the map
 * is there without colours, so nothing moves when the numbers arrive.
 */
export function OverviewWaiting() {
  const slow = useSlow();
  return (
    <div aria-busy="true">
      <OverviewTop note="">
        <p className="statement" role="status">
          {slow ? (
            <>
              <strong>The gateway is waking up.</strong> It sleeps when nobody uses it, and needs about a minute to
              start. This page goes on by itself.
            </>
          ) : (
            "Loading"
          )}
        </p>
        <div className="figures figures-waiting" aria-hidden="true">
          {[2, 2, 1].map((figures, group) => (
            <div key={group}>
              <svg className="figure-line">
                <rect className="part-waiting" width="100%" height="4" rx="2" />
              </svg>
              <dl>
                {Array.from({ length: figures }, (_, index) => (
                  <div key={index}>
                    <dt />
                    <dd />
                    <dd className="figure-before" />
                  </div>
                ))}
              </dl>
            </div>
          ))}
        </div>
      </OverviewTop>
      <div className="map-band map-band-always network-band" aria-hidden="true">
        <div className="page">
          <p className="heading">Where they went</p>
          <div className="network-parts">
            <svg className="network network-wide" viewBox="0 0 1000 310">
              <path className="ghost" d="M14 85H216L250 51H378" strokeWidth="36" />
              <path className="ghost" d="M14 130H890" strokeWidth="50" />
              <path className="ghost" d="M14 166H216L302 252H890" strokeWidth="20" />
            </svg>
            <svg className="network network-tall" viewBox="0 0 354 480">
              <path className="ghost" d="M134 74V120L44 210V230" strokeWidth="18" />
              <path className="ghost" d="M158 74V400" strokeWidth="24" />
              <path className="ghost" d="M182 74V120L282 220V400" strokeWidth="10" />
            </svg>
            <div className="lines lines-waiting" />
          </div>
        </div>
      </div>
    </div>
  );
}
