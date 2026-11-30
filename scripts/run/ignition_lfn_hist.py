# Sylvio Dos Reis, Micah Yoon, 2026
# Uses alpha shaped satellite perimeters to generate an ignition matrix that lerps from the ignition_start_time in the config to the first spotted satellite frame.

import sys
import datetime
import numpy as np
import pandas as pd
import os
import geopandas as gpd
from scipy.ndimage import distance_transform_edt
from netCDF4 import Dataset
import matplotlib.path as path
import matplotlib.pyplot as plt
from alpha_shapes.alpha_shapes import Alpha_Shaper
import sys
import json
import f90nml
import xarray as xr

utils_path = f"{os.environ['PCB_SCRIPTS_DIR']}/utils"
out_path = os.environ["PCB_OUT_DIR"]
os.system(f"python {os.environ['PCB_OVERWRITE_PROFILE_VARS']}")

sys.path.append(utils_path)
from geoutils import bound_expansion

INFTY = 9.99e6

bounds = ()
with open(f'{out_path}/profile/config.json', 'r') as f:
    data = json.load(f)
    run_start_time_str = data["run_start_time"]
    ignition_start_time_str = data["ignition_start_time"]
    bounds = tuple(data["bounds"])
north, east, south, west = bound_expansion(( bounds[0][1], bounds[0][0]), (bounds[1][1], bounds[1][0]))
print(f"North: {north}, East: {east}, South: {south}, West: {west}")

with open(f"{out_path}/profile/profile", 'r') as p:
    name = p.read().strip()
print(name)

format_string = '%Y-%m-%d_%H:%M:%S'
# Convert to datetime object
run_start_utc = datetime.datetime.strptime(run_start_time_str, format_string).replace(tzinfo=datetime.timezone.utc)
ignition_start_time = datetime.datetime.strptime(ignition_start_time_str, format_string).replace(tzinfo=datetime.timezone.utc)
wrfout_ref = "/path/to/wrfout_d03_ref"

wrfin = f"{out_path}/output/{name}/real_em/wrfinput_d03"
namelist_file = f"{out_path}/profile/namelist.input"

def read_wrffile(var, fname):
    with Dataset(fname, 'r') as fnc:
        dat = fnc.variables[var][:]
        return np.squeeze(dat)


def write_wrffile(var, data, fname):
    with Dataset(fname, 'r+') as fnc:
        if len(fnc.variables[var].shape) == 3:
            fnc.variables[var][0, :, :] = data
        else:
            fnc.variables[var][:] = data

tign  = read_wrffile('TIGN_G', wrfin)
xlat  = read_wrffile('XLAT', wrfin)
xlon  = read_wrffile('XLONG', wrfin)

nml = f90nml.read(namelist_file)
dom = 2  # d03 (0=d01, 1=d02, 2=d03)
sr_x = nml["domains"]["sr_x"][dom]
sr_y = nml["domains"]["sr_y"][dom]
nx, ny = xlat.shape

fire_nx = nx * sr_x
fire_ny = ny * sr_y

lat_fire = np.empty((fire_ny, fire_nx))
lon_fire = np.empty((fire_ny, fire_nx))

for j in range(ny):
    for i in range(nx):
        if i != nx - 1:
            dlon = xlon[j, i + 1] - xlon[j, i]
            dylon = xlat[j, i + 1] - xlat[j, i] # The change in latitude moving one cell to the right
        if j != ny - 1:
            dlat = xlat[j + 1, i] - xlat[j, i]
            dxlat = xlon[j + 1, i] - xlon[j, i] #The change in longitude moving one cell down

        # Essentially, I'm approximating the coordinates of the box by using the difference between the XLAT, and XLON which represent the middle coordinates of the boxes.
        # Top edge
        top_left_lat  = xlat[j, i] - dlat / 2 - dylon / 2
        top_left_lon  = xlon[j, i] - dlon / 2 - dxlat / 2
        top_right_lat = xlat[j, i] - dlat / 2 + dylon / 2
        top_right_lon = xlon[j, i] + dlon / 2 - dxlat / 2

        # Bottom Edge
        bottom_left_lat  = xlat[j, i] + dlat / 2 - dylon / 2
        bottom_left_lon  = xlon[j, i] - dlon / 2 + dxlat / 2
        bottom_right_lat = xlat[j, i] + dlat / 2 + dylon / 2
        bottom_right_lon = xlon[j, i] + dlon / 2 + dxlat / 2


        # Interpolate along top and bottom edges
        lat_top = np.linspace(top_left_lat, top_right_lat, sr_x)
        lat_bottom = np.linspace(bottom_left_lat, bottom_right_lat, sr_x)
        
        lon_top = np.linspace(top_left_lon, top_right_lon, sr_x)
        lon_bottom = np.linspace(bottom_left_lon, bottom_right_lon, sr_x)

        # Interpolate between top and bottom
        lat_block = np.array([
            np.linspace(lat_top[k], lat_bottom[k], sr_y)
            for k in range(sr_x)
        ]).T

        lon_block = np.array([
            np.linspace(lon_top[k], lon_bottom[k], sr_y)
            for k in range(sr_x)
        ]).T

        
        # Insert into fire grid
        js = j * sr_y
        is_ = i * sr_x

        lat_fire[js:js + sr_y, is_:is_ + sr_x] = lat_block
        lon_fire[js:js + sr_y, is_:is_ + sr_x] = lon_block

print("Top-left :", lat_fire[0, 0], lon_fire[0, 0])
print("Top-right:", lat_fire[0, -2], lon_fire[0, -1])
print("Bottom-left:", lat_fire[-1, 0], lon_fire[-1, 0])
print("Bottom-right:", lat_fire[-1, -1], lon_fire[-1, -1])

def to_utc_dt(row):
    date_val = row['ACQ_DATE']
    date_str = date_val.split(' ')[0] if isinstance(date_val, str) else pd.Timestamp(date_val).strftime('%Y-%m-%d')
    time_num = str(int(row['ACQ_TIME'])).zfill(4)
    dt = datetime.datetime.strptime(date_str + time_num, '%Y-%m-%d%H%M')
    return dt.replace(tzinfo=datetime.timezone.utc)

gdfs = []
for profile in os.scandir(f"{out_path}/profile/satellite_detection_shapes"):
    if not profile.is_file() or not profile.name.endswith(".shp"):
        continue
    data = os.path.join(profile.path)
    g = gpd.read_file(data)
    g["ACQ_DATETIME"] =  g.apply(to_utc_dt, axis=1)
    gdfs.append(g)


gdf = gpd.GeoDataFrame(pd.concat(gdfs))

ignition_output_path = f"{out_path}/output/{name}/ignition" 
os.makedirs(ignition_output_path, exist_ok=True)

fig, ax = plt.subplots(figsize=(8, 8))
gdf.plot(ax=ax, color='lightblue', edgecolor='blue', alpha=0.5, zorder=1)
gdf.plot(ax=ax, color='red', markersize=20, zorder=2)
ax.set_title(f"satellite Detections from all {name} files")
ax.set_xlabel('Longitude')
ax.set_ylabel('Latitude')

if os.path.exists(f"{ignition_output_path}/all_satellite_detections.png"):
    os.remove(f"{ignition_output_path}/all_satellite_detections.png")
plt.savefig(f"{ignition_output_path}/all_satellite_detections.png")

def filter_bounds(gdf, north, east, south, west):
    gdf2 = gdf[gdf.LONGITUDE >= west]
    gdf2 = gdf2[gdf2.LATITUDE <= north]
    gdf2 = gdf2[gdf2.LONGITUDE <= east]
    gdf2 = gdf2[gdf2.LATITUDE >= south]
    return gdf2

def filter_time(gdf, time, window=2.0):
    start_time = time - datetime.timedelta(hours=window / 2)
    end_time = time + datetime.timedelta(hours=window / 2)
    gdf2 = gdf[gdf.ACQ_DATETIME >= start_time]
    gdf2 = gdf2[gdf2.ACQ_DATETIME <= end_time]
    return gdf2, start_time, end_time

gdf = filter_bounds(gdf, north, east, south, west)

fig, ax = plt.subplots(figsize=(8, 8))
gdf.plot(ax=ax, color='lightblue', edgecolor='blue', alpha=0.5, zorder=1)
gdf.plot(ax=ax, color='red', markersize=20, zorder=2)
ax.set_title(f"Cropped satellite Detections from {name}")
ax.set_xlabel('Longitude')
ax.set_ylabel('Latitude')

if os.path.exists(f"{ignition_output_path}/satellite_detections_in_bounds.png"):
    os.remove(f"{ignition_output_path}/satellite_detections_in_bounds.png")
plt.savefig(f"{ignition_output_path}/satellite_detections_in_bounds.png")

ignition_time = gdf.ACQ_DATETIME.min()
print(f"Detected Ignition at {ignition_time}")

gdf, start_time, end_time = filter_time(gdf, ignition_time, window=3)
print(f"Selecting points between {start_time} and {end_time}")

points = np.array([(geom.x, geom.y) for geom in gdf.geometry])  # (lon, lat)

shaper = Alpha_Shaper(points)
alpha_opt, alpha_shape = shaper.optimize()
print(f"Optimal alpha: {alpha_opt}")

alpha_gdf = gpd.GeoSeries([alpha_shape], crs=gdf.crs)

fig, ax = plt.subplots(figsize=(8, 8))
alpha_gdf.plot(ax=ax, color='lightblue', edgecolor='blue', alpha=0.5, zorder=1)
gdf.plot(ax=ax, color='red', markersize=20, zorder=2)
ax.set_title(f"Fire area from {start_time} to {end_time}")
ax.set_xlabel('Longitude')
ax.set_ylabel('Latitude')

if os.path.exists(f"{ignition_output_path}/ignition_area.png"):
    os.remove(f"{ignition_output_path}/ignition_area.png")
plt.savefig(f"{ignition_output_path}/ignition_area.png")

def rings_from_alpha_shape(alpha_shape_geom):
    """
    Convert a Shapely Polygon/MultiPolygon (lon, lat order, from Alpha_Shaper)
    into a list of (N, 2) [lon, lat] rings -- one per lobe -- for mask_perim.
    """
    poly = alpha_shape_geom
    if poly.geom_type == 'MultiPolygon':
        geoms = list(poly.geoms)
    else:
        geoms = [poly]
    return [np.array(g.exterior.coords) for g in geoms]

def mask_perim(perim, coords):
    """perim: (lon, lat) ring. coords: [lon_grid, lat_grid]."""
    lon, lat = coords
    mp = path.Path(perim, closed=True)
    pts = np.array((lon.flatten(), lat.flatten())).T
    mask = mp.contains_points(pts).reshape(lat.shape)
    return mask

print("Grid shapes -- lat_fire:", lat_fire.shape, "lon_fire:", lon_fire.shape, "TIGN_G:", tign.shape)
print("lat_fire range:", lat_fire.min(), lat_fire.max())
print("lon_fire range:", lon_fire.min(), lon_fire.max())

# Build rings + mask on the WRF fire grid -- keep ALL lobes, not just the largest
rings = rings_from_alpha_shape(alpha_shape)
coords = [lon_fire, lat_fire]

masks = [mask_perim(ring, coords) for ring in rings]
mask = np.logical_or.reduce(masks)

print(f"Mask pixel count: {mask.sum()}")


# Generate Gradual Growth Distance Matrix
interior_distances = distance_transform_edt(mask)
mask_vals = interior_distances[mask]

if len(mask_vals) > 0 and mask_vals.max() > mask_vals.min():
    normalized_depth = np.zeros_like(interior_distances)
    min_d, max_d = mask_vals.min(), mask_vals.max()
    normalized_depth[mask] = (interior_distances[mask] - min_d) / (max_d - min_d)
else:
    normalized_depth = np.zeros_like(interior_distances)


# Interpolate the Ignition Matrix Timeline
# t_start/t_end are seconds relative to run_start_utc
t_start = (ignition_start_time - run_start_utc).total_seconds()
t_end = (ignition_time - run_start_utc).total_seconds()

print(f"t_start = {t_start}s ({ignition_start_time})")
print(f"t_end   = {t_end}s ({ignition_time})")
if t_start > t_end:
    print("[WARNING] Ignition start time is after end time")
gradual_growth_tign = t_end - (t_end - t_start) * normalized_depth


# Map values into TIGN_G layout and save

tign_new = np.full(tign.shape, INFTY) 

# Ignore the last srx 
valid = tign_new[:fire_ny, :fire_nx]
valid[mask] = gradual_growth_tign[mask]
tign_new[:fire_ny, :fire_nx] = valid


max_ig = np.max(tign_new, where=(tign_new < INFTY), initial=-np.inf)
min_ig = np.min(tign_new, where=(tign_new < INFTY), initial=np.inf)
lfn = xr.where(tign_new < INFTY, ((tign_new - max_ig)/(max_ig - min_ig)), 1)
lfn = xr.where((np.abs(lfn) < 0.275) & (lfn != 1), 0 , lfn)

fuel = read_wrffile('NFUEL_CAT', wrfin)
fuel = xr.where(lfn<0, 14, fuel)



# Save configuration changes back into your wrfinput file
write_wrffile('LFN_HIST', lfn, wrfin)
write_wrffile('NFUEL_CAT', fuel, wrfin)



print("\n[Success] Injected gradual growth timeline matrix into TIGN_G successfully!")
print(f"Ignition start: {valid[mask].min()}s | Edge target: {valid[mask].max()}s")
