# Sylvio Dos Reis, 2026
# Plots column-integrated cloud water, cloud ice and fire smoke (kg/m2) over the terrain by frame, with the simulated fire perimeter and surface wind.
# Then combines each frame into a gif and an mp4
import sys
_, utils_path, profile, analysis_path = sys.argv

import os
import json
import sys
import datetime
import numpy as np
import geopandas as gpd
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm
from netCDF4 import Dataset
import imageio.v2 as imageio
from alpha_shapes.alpha_shapes import Alpha_Shaper
from wrf import getvar, to_np

sys.path.append(utils_path)
from geoutils import bound_expansion

print(profile)
analysis_dir = f"{analysis_path}{os.path.basename(profile)}"
print(analysis_dir)
gif_timestep = 1/12
gif_fps = 4

# --- Plot / grid config -------------------------------------------------------
SR = 7                  # fire subgrid ratio (sr_x / sr_y from the namelist)
WIND_LEVEL = 0           # vertical level index for wind quiver (0 = surface)
QUIVER_SKIP = 12         # quiver arrow density
tag = 'Fire perimeter (φ=0)'
linecolor = 'red'
NBAC = False             # unused in this script, no NBAC shapefile is wired in
SMOKE_VAR = 'fire_smoke'
QC_THRESH = 1e-6
QC_LEVELS = np.linspace(QC_THRESH, 5e-3, 15)
QI_THRESH = 1e-5
QI_LEVELS = np.linspace(QI_THRESH, 1e-3, 15)
SM_THRESH = 1e-6
SM_LEVELS = np.linspace(SM_THRESH, 1e-2, 15)
QC_COL_THRESH = 1e-3 # kg/m2, bounds for the density-weighted column amounts on the maps
QC_COL_LEVELS = np.logspace(-3, 0, 15)
QI_COL_THRESH = 1e-3 # kg/m2
QI_COL_LEVELS = np.logspace(-3, 0, 15)
SM_COL_THRESH = 1e-4 # check the fire_smoke units, then set the top from the printed max
SM_COL_LEVELS = np.logspace(-4, 0, 15)

# Discrete norms shared by the contours and the colour bars: one colour per level bin, so the bars show blocks instead of a gradient
QC_COL_NORM = BoundaryNorm(QC_COL_LEVELS, 256, extend='max')
SM_COL_NORM = BoundaryNorm(SM_COL_LEVELS, 256, extend='max')

def load_wrfout(data_dir, date_str):
    path = f'{data_dir}wrfout_d03_{date_str}'
    return Dataset(path)


def to_utc_dt(row):
    date_val = row['ACQ_DATE']
    date_str = date_val.split(' ')[0] if isinstance(date_val, str) else pd.Timestamp(date_val).strftime('%Y-%m-%d')
    time_num = str(int(row['ACQ_TIME'])).zfill(4)
    dt = datetime.datetime.strptime(date_str + time_num, '%Y-%m-%d%H%M')
    return dt.replace(tzinfo=datetime.timezone.utc)


def filter_time(gdf, time, window=2.0):
    start_time = time - datetime.timedelta(hours=window / 2)
    end_time = time + datetime.timedelta(hours=window / 2)
    gdf2 = gdf[gdf.ACQ_DATETIME >= start_time]
    gdf2 = gdf2[gdf2.ACQ_DATETIME <= end_time]
    return gdf2, start_time, end_time

def filter_confidence(gdf, confidence=30):
    start_time = time - datetime.timedelta(hours=window / 2)
    end_time = time + datetime.timedelta(hours=window / 2)
    gdf2 = gdf[gdf.ACQ_DATETIME >= start_time]
    gdf2 = gdf2[gdf2.ACQ_DATETIME <= end_time]
    return gdf2, start_time, end_time

def relax_zone_remover(arr, sr):
    return arr[sr:-sr, sr:-sr]


def fire_perimeter_plot(ax, xf, yf, lfn, color='red', zorder=1, label='Fire perimeter (φ=0)'):
    if label is None:
        label = 'Fire perimeter (φ=0)'
    lfn_c = relax_zone_remover(lfn, SR)
    xf_c = relax_zone_remover(xf, SR)
    yf_c = relax_zone_remover(yf, SR)
    ax.contour(xf_c, yf_c, lfn_c, levels=[0], colors=color, linewidths=1.5, zorder=zorder)
    ax.plot([], [], color=color, label=label)

def read_var(ds, name, timeidx=0):
    return np.array(ds.variables[name][timeidx])


def destagger(arr, axis):
    lo = np.take(arr, np.arange(arr.shape[axis] - 1), axis=axis)
    hi = np.take(arr, np.arange(1, arr.shape[axis]), axis=axis)
    return (lo + hi) / 2.0


def earth_relative_wind(ds, level, timeidx=0):
    u_stag = read_var(ds, 'U', timeidx)   # (bottom_top, south_north, west_east_stag)
    v_stag = read_var(ds, 'V', timeidx)   # (bottom_top, south_north_stag, west_east)
    u = destagger(u_stag, axis=2)[level]  # -> (south_north, west_east)
    v = destagger(v_stag, axis=1)[level]

    cosalpha = read_var(ds, 'COSALPHA', timeidx)
    sinalpha = read_var(ds, 'SINALPHA', timeidx)
    u_earth = u * cosalpha - v * sinalpha
    v_earth = u * sinalpha + v * cosalpha
    return u_earth, v_earth


def wind_plot(ax, data, xcoords, ycoords, level, quiver_skip, color='white'):
    u2d, v2d = earth_relative_wind(data, level)
    qv = ax.quiver(
        xcoords[::quiver_skip, ::quiver_skip], ycoords[::quiver_skip, ::quiver_skip],
        u2d[::quiver_skip, ::quiver_skip], v2d[::quiver_skip, ::quiver_skip],
        color=color, scale=300, scale_units='width',
        pivot='tail', width=0.002
    )
    return qv


def alpha_shape_from_points(points_gdf, min_points=4):
    if len(points_gdf) < min_points:
        return None
    points = np.array([(geom.x, geom.y) for geom in points_gdf.geometry])
    try:
        shaper = Alpha_Shaper(points)
        alpha_opt, alpha_shape = shaper.optimize()
    except Exception as e:
        print(f"Alpha shape fit failed ({len(points_gdf)} points): {e}")
        return None
    return gpd.GeoSeries([alpha_shape], crs=points_gdf.crs)


# --- Load config --------------------------------------
bounds = ()
with open(f"{profile}/profile/config.json", 'r') as f:
    data = json.load(f)
    bounds = tuple(data["bounds"])
with open(f"{profile}/profile/profile", 'r') as p:
    name = p.read().strip()
north, east, south, west = bound_expansion((bounds[0][1], bounds[0][0]), (bounds[1][1], bounds[1][0]))
print(f"North: {north}, East: {east}, South: {south}, West: {west}")
print(name)

wrfouts = {}

cloud_output_path = f"{analysis_dir}/atmosphere/cloud"
os.makedirs(cloud_output_path, exist_ok=True)

# --- Index available wrfout files by time -------------------------------------
format_string = '%Y-%m-%d_%H:%M:%S'
for out_file in os.scandir(f"{profile}"):
    if not out_file.is_file():
        continue
    if not out_file.name.startswith("wrfout_d03"):
        continue
    time_str = out_file.name[len("wrfout_d03_"):]
    out_time = datetime.datetime.strptime(time_str, format_string).replace(tzinfo=datetime.timezone.utc)
    wrfouts[out_file.path] = out_time
start_time = min(wrfouts.values())
end_time = max(wrfouts.values())

# Open the earliest wrfout once for TIGN_G (ignition time). It is loaded for reference but not plotted in this script.
earliest_file = min(wrfouts, key=wrfouts.get)
with Dataset(os.path.join(profile, earliest_file)) as ds0:
    ignition = read_var(ds0, 'TIGN_G')
ignition = relax_zone_remover(ignition, SR)
ignition_masked = np.ma.masked_where(ignition >= 1e6, ignition)

# --- Main loop: one frame per gif_timestep ------------------------------------
current_time = start_time
i = 0
saved_files = []  # track filenames in order for the GIF and mp4
while current_time <= end_time:
    closest_wrfout = None
    for wname, wtime in wrfouts.items():
        if wtime <= current_time and (closest_wrfout is None or closest_wrfout[1] < wtime):
            closest_wrfout = (wname, wtime)

    if closest_wrfout is None:
        current_time += datetime.timedelta(hours=gif_timestep)
        continue

    print(f"Frame: {current_time}, wrfout: {closest_wrfout[1]}")

    with Dataset(os.path.join(profile, closest_wrfout[0])) as ds:
        # Atmospheric grid coords (degrees lat/lon for real data — NOT km)
        xlon = read_var(ds, 'XLONG')   # (south_north, west_east)
        xlat = read_var(ds, 'XLAT')

        # Fire subgrid coords
        xf = read_var(ds, 'FXLONG')    # (south_north_subgrid, west_east_subgrid)
        yf = read_var(ds, 'FXLAT')

        # Fire and terrain fields
        lfn = read_var(ds, 'LFN')      # level-set function
        hgt = read_var(ds, 'HGT')      # terrain height (atm grid)
        rho = to_np(getvar(ds, "pressure")) * 100 / (287.04 * to_np(getvar(ds, "tk"))) # air density (kg/m3)
        dz = np.diff((read_var(ds, 'PH') + read_var(ds, 'PHB')) / 9.81, axis=0) # layer thickness (m)
        qcloud = (to_np(getvar(ds, "QCLOUD")) * rho * dz).sum(axis=0) # column amount (kg/m2)
        qice = (to_np(getvar(ds, "QICE")) * rho * dz).sum(axis=0) # column amount (kg/m2)
        if "fire_smoke" in ds.variables:
            smoke = (read_var(ds, "fire_smoke") * rho * dz).sum(axis=0)
        elif "tr17_1" in ds.variables:
            smoke = (read_var(ds, "tr17_1") * rho * dz).sum(axis=0)
        else:
            smoke = np.zeros_like(qcloud)   # nothing to plot this frame

        print(f"max qcloud: {qcloud.max():.2e}  qice: {qice.max():.2e}  smoke: {smoke.max():.2e}")

        qcloud_m = np.ma.masked_where(qcloud < QC_COL_THRESH, qcloud)
        qice_m   = np.ma.masked_where(qice   < QI_COL_THRESH, qice)
        smoke_m  = np.ma.masked_where(smoke  < SM_COL_THRESH, smoke)

        fig, axes = plt.subplots(1, 2, figsize=(22, 10))
        fig.subplots_adjust(left=0.05, right=0.93, bottom=0.08, top=0.92, wspace=0.6) # fixed layout, colour bars sit in their own inset axes so they never resize the panels
        ax1, ax2 = axes
        for ax in axes.ravel():
            ax.set_box_aspect(1) # every panel is drawn as a square box

        # ── LEFT PANEL: terrain + fire perimeter + wind + qcloud + qice ──
        CS = ax1.contourf(xlon, xlat, hgt, levels=20, cmap='gray')
        cbar1 = fig.colorbar(CS, cax=ax1.inset_axes([1.03, 0, 0.03, 1]))
        cbar1.set_label('Terrain height (m)')

        qv = wind_plot(ax1, ds, xlon, xlat, WIND_LEVEL, QUIVER_SKIP, color='white')
        qv.set_zorder(3) # draw the arrows on top of the QCLOUD fill
        plt.quiverkey(qv, 0.82, 0.95, U=10, label='10 m/s', labelpos='E', coordinates='figure', color='k')

        fire_perimeter_plot(ax1, xf, yf, lfn, color=linecolor, label=tag, zorder= 4)

        CSq = ax1.contourf(xlon, xlat, qcloud_m, levels=QC_COL_LEVELS, norm=QC_COL_NORM, cmap='Blues', alpha=0.6, extend='max', zorder=2)
        cbarq = fig.colorbar(plt.cm.ScalarMappable(norm=QC_COL_NORM, cmap='Blues'), cax=ax1.inset_axes([1.23, 0, 0.03, 1]), extend='max', alpha=0.6, ticks=QC_COL_LEVELS, format='%.1e') # discrete colour bar
        cbarq.set_label('QCLOUD column (kg/m²)')

        ax1.contour(xlon, xlat, qice_m, levels=QI_COL_LEVELS, colors='plum', linewidths=0.8, zorder=3)
        ax1.plot([], [], color='plum', label='QICE (column)')

        ax1.set_title('Terrain + fire perimeter + wind')
        ax1.set_xlabel('Longitude (°)')
        ax1.set_ylabel('Latitude (°)')
        ax1.legend(loc='upper left', fontsize=8)

        # ── RIGHT PANEL: qcloud + qice + fire smoke ──
        xf_c = relax_zone_remover(xf, SR)
        yf_c = relax_zone_remover(yf, SR)

        if qcloud_m.count() > 0:
            ax2.contour(xlon, xlat, qcloud_m, levels=QC_COL_LEVELS, colors='cornflowerblue', linewidths=0.8, zorder=3)
            ax2.plot([], [], color='cornflowerblue', label='QCLOUD (column)')

        if qice_m.count() > 0:
            ax2.contour(xlon, xlat, qice_m, levels=QI_COL_LEVELS, colors='plum', linewidths=0.8, zorder=3)
            ax2.plot([], [], color='plum', label='QICE (column)')

        CSs = ax2.contourf(xlon, xlat, smoke_m, levels=SM_COL_LEVELS, norm=SM_COL_NORM, cmap='gray_r', alpha=0.6, extend='max', zorder=3)
        fig.colorbar(plt.cm.ScalarMappable(norm=SM_COL_NORM, cmap='gray_r'), cax=ax2.inset_axes([1.03, 0, 0.03, 1]), extend='max', alpha=0.6, ticks=SM_COL_LEVELS, format='%.1e').set_label('fire_smoke column')

        fire_perimeter_plot(ax2, xf, yf, lfn, color=linecolor, label=tag, zorder=5)

        ax2.set_title('QCLOUD + QICE + fire smoke')
        ax2.set_xlabel('Longitude (°)')
        ax2.set_ylabel('Latitude (°)')
        ax2.legend(loc='upper left', fontsize=8)

        fig.suptitle(current_time.strftime(format_string))
        frame_name = current_time.strftime("%Y%m%d-%H%M")
        frame_path = f"{cloud_output_path}/cloud_{frame_name}.png"
        plt.savefig(frame_path, dpi=150) # no bbox_inches='tight' so every frame is exactly the same size
        plt.close(fig)
        saved_files.append(frame_path)

    i += 1
    current_time += datetime.timedelta(hours=gif_timestep)

print(f"Saved {i} frames to {cloud_output_path}")

# --- Assemble the frames into a GIF and an mp4 -------------------------------------------
if len(saved_files) > 1:
    gif_path = f"{cloud_output_path}/cloud_animation.gif"
    with imageio.get_writer(gif_path, mode='I', fps=gif_fps, loop=0) as writer:
        for fname in saved_files:
            writer.append_data(imageio.imread(fname))
    print(f'Saved animation: {gif_path}')

    video_path = f"{cloud_output_path}/cloud_animation.mp4"
    with imageio.get_writer(video_path, fps=gif_fps, codec='libx264', quality=8, pixelformat='yuv420p') as writer:
        for fname in saved_files:
            writer.append_data(imageio.imread(fname))
    print(f'Saved video: {video_path}')
else:
    print('No frames were saved — skipping GIF and video creation.')