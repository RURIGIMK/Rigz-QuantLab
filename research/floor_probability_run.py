exec(open("research/floor_probability_sim.py").read().split('if __name__')[0])
for floor in (4500, 3500):
    for HZ, lab in ((5, "1 week"), (21, "1 month"), (63, "3 months"), (126, "6 months"), (252, "1 year")):
        ss = [i for i in starts if i + HZ < n]
        r = [run(i, HZ, k=2.0, halt_ksh=floor, room_frac=0.5, min_atr=0.5) for i in ss]
        stopped = np.array([x[4] for x in r]); own = np.array([x[1] for x in r]); tot = np.array([x[0] for x in r])
        print(f"floor {floor}: trading stopped within {lab:8}: {stopped.mean():.0%} | own capital when stopped "
              f"median KSh {np.median(own[stopped]) if stopped.any() else 0:,.0f} | avg total incl. vault KSh {tot.mean():,.0f} | "
              f"ended ahead {np.mean(tot > 5000):.0%}")
