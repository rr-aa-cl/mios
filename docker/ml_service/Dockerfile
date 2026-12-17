# ROS 2 Jazzy, as on the robot PC: the service publishes each trial result on
# /<MIOS_ROS_NAMESPACE>/ml_result (std_msgs/String). Ubuntu 24.04 marks its
# Python as externally managed, so pip installs next to the ROS packages.
FROM ros:jazzy-ros-core

ENV DEBIAN_FRONTEND=noninteractive
# No ffmpeg: the service never records video (the recorder import is disabled)
# and it alone added about 350 MB. std_msgs comes with ros-core.
RUN apt-get update && apt-get install -y --no-install-recommends python3-pip \
    && rm -rf /var/lib/apt/lists/*
# --no-cache-dir keeps pip's download cache out of the image.
RUN pip3 install --no-cache-dir --break-system-packages --ignore-installed \
      numpy scipy pymongo scikit-learn requests pyDOE3 scikit-optimize \
      websockets deap ifaddr redis

COPY ml_service/ /mios_mls/
COPY python/mios_examples.py /mios_mls/mios_examples.py
# ProblemDefinitionFactory resolves the default skill contexts from the
# repository-level Python taxonomy.  Include those files in the standalone
# learning-service image as well.
COPY python/taxonomy/default_contexts/ /python/taxonomy/default_contexts/

EXPOSE 8000 8001

# Supervisor, readiness probe and stop hook for Compose and Kubernetes.
COPY docker/ml_service/mls_runtime.py /usr/local/bin/mls_runtime.py

WORKDIR /mios_mls

# ros_entrypoint.sh of the base image sources /opt/ros/jazzy/setup.bash.
CMD ["python3", "/usr/local/bin/mls_runtime.py", "start"]
